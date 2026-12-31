from contextlib import asynccontextmanager
from datetime import datetime, timezone
import logging
import math
from pathlib import Path
from typing import AsyncIterator, Literal
from uuid import uuid4

import cv2
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from autoscorervision.calibration import CalibrationStore
from autoscorervision.camera import CameraManager
from autoscorervision.config import Settings
from autoscorervision.backend_client import (
    ObservationOutbox,
    build_vision_observation,
)
from autoscorervision.detector import FrameChangeDetector
from autoscorervision.fixtures import FixtureRecorder
from autoscorervision.fusion import fuse_board_predictions
from autoscorervision.tip_model import HogDartTipModel

logger = logging.getLogger(__name__)
_STATIC_DIR = Path(__file__).parent / "static"


class Point2D(BaseModel):
    x: float
    y: float


class PixelPoint(BaseModel):
    x: float = Field(ge=0)
    y: float = Field(ge=0)


class PixelRegion(BaseModel):
    x: float = Field(ge=0)
    y: float = Field(ge=0)
    width: float = Field(gt=0)
    height: float = Field(gt=0)


class CalibrationPoint(BaseModel):
    image: Point2D
    board: Point2D


class CalibrationRequest(BaseModel):
    imageWidth: int
    imageHeight: int
    points: list[CalibrationPoint]


class ProjectionRequest(BaseModel):
    image: Point2D
    imageWidth: int
    imageHeight: int


class TestFixtureStartRequest(BaseModel):
    description: str = ""
    maximumTipErrorMm: float = 25.0


class TestFixtureLabelRequest(BaseModel):
    cameraId: int
    image: Point2D


class TestFixtureBoardLabelRequest(BaseModel):
    targetBoardMm: Point2D
    viewVisibility: dict[int, bool]
    labelSource: Literal["manual_board", "model_confirmed"] = "manual_board"
    flightImagePointsPx: dict[int, Point2D | None] | None = None
    flightImageRegionsPx: dict[int, PixelRegion | None] | None = None


class CameraPrediction(BaseModel):
    cameraId: int = Field(ge=0)
    status: Literal[
        "candidate",
        "candidate_uncalibrated",
        "no_candidate",
        "missing_baseline",
        "camera_unavailable",
        "model_error",
        "projection_error",
    ]
    detail: str | None = None
    imagePoint: PixelPoint | None = None
    boardMm: Point2D | None = None
    score: float | None = None


class FusedPrediction(BaseModel):
    status: Literal[
        "agreement",
        "outlier_review",
        "single_view",
        "disagreement",
        "no_candidates",
    ]
    boardMm: Point2D | None
    cameraIds: list[int]
    outlierCameraIds: list[int]
    maxDisagreementMm: float | None = Field(default=None, ge=0)
    toleranceMm: float = Field(gt=0)
    reviewRequired: Literal[True]
    detail: str | None = None


class ObservationSubmissionRequest(BaseModel):
    eventId: str | None = None
    modelType: str = Field(min_length=1)
    capturedAt: datetime
    cameras: list[CameraPrediction]
    fusion: FusedPrediction


def create_app(settings: Settings | None = None) -> FastAPI:
    app_settings = settings or Settings.from_environment()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.observation_outbox = ObservationOutbox(
            app_settings.observation_outbox_path,
            app_settings.backend_url,
            app_settings.backend_timeout_seconds,
        )
        cameras = CameraManager(app_settings)
        cameras.start()
        app.state.cameras = cameras
        app.state.detector = FrameChangeDetector()
        app.state.calibrations = CalibrationStore(app_settings.calibration_path)
        app.state.fixture_recorder = FixtureRecorder(app_settings.test_fixture_path)
        try:
            app.state.tip_model = HogDartTipModel.load(app_settings.tip_model_path)
            app.state.tip_model_error = None
        except ValueError as error:
            app.state.tip_model = None
            app.state.tip_model_error = str(error)
            logger.warning("Dart-tip prototype is unavailable: %s", error)
        try:
            yield
        finally:
            cameras.stop()

    app = FastAPI(
        title="AutoScorer Vision",
        version="0.1.0",
        description="USB camera capture and dart-detection prototype.",
        lifespan=lifespan,
    )

    @app.get("/calibration", include_in_schema=False)
    def calibration_page() -> FileResponse:
        return FileResponse(_STATIC_DIR / "calibration.html")

    @app.get("/test-fixtures", include_in_schema=False)
    def test_fixture_page() -> FileResponse:
        return FileResponse(_STATIC_DIR / "fixture_capture.html")

    @app.get("/health")
    def health(request: Request) -> dict[str, object]:
        cameras = request.app.state.cameras
        statuses = [cameras.get(camera_id).status() for camera_id in cameras.camera_ids()]
        connected_count = sum(status.connected for status in statuses)
        return {
            "status": "ok" if connected_count == len(statuses) else "degraded",
            "connectedCameras": connected_count,
            "configuredCameras": len(statuses),
        }

    @app.get("/cameras")
    def list_cameras(request: Request) -> list[dict[str, object]]:
        cameras = request.app.state.cameras
        return [
            vars(cameras.get(camera_id).status())
            for camera_id in cameras.camera_ids()
        ]

    @app.get("/cameras/{camera_id}/snapshot")
    def snapshot(camera_id: int, request: Request) -> Response:
        camera = request.app.state.cameras.get(camera_id)
        if camera is None:
            raise HTTPException(status_code=404, detail="Unknown camera index")
        frame = camera.read_frame()
        if frame is None:
            raise HTTPException(status_code=503, detail="Camera has no frame available")
        ok, encoded = cv2.imencode(".jpg", frame)
        if not ok:
            logger.error("Failed to encode snapshot from camera %s", camera_id)
            raise HTTPException(status_code=500, detail="Could not encode camera snapshot")
        return Response(content=encoded.tobytes(), media_type="image/jpeg")

    @app.get("/tip-model/status")
    def tip_model_status(request: Request) -> dict[str, object]:
        model = getattr(request.app.state, "tip_model", None)
        return {
            "ready": model is not None,
            "modelType": "opencv_hog_linear_svm",
            "detail": (
                None
                if model is not None
                else getattr(
                    request.app.state,
                    "tip_model_error",
                    "The trained dart-tip prototype is not loaded",
                )
            ),
        }

    @app.get("/tip-model/predictions")
    def tip_model_predictions(request: Request) -> dict[str, object]:
        model = getattr(request.app.state, "tip_model", None)
        if model is None:
            detail = getattr(
                request.app.state,
                "tip_model_error",
                "The trained dart-tip prototype is not loaded",
            )
            raise HTTPException(status_code=503, detail=detail)

        cameras = request.app.state.cameras
        detector = request.app.state.detector
        calibrations = request.app.state.calibrations
        captured_at = datetime.now(timezone.utc).isoformat()
        camera_results = []
        for camera_id in cameras.camera_ids():
            camera = cameras.get(camera_id)
            if camera is None:
                camera_results.append(
                    {
                        "cameraId": camera_id,
                        "status": "camera_unavailable",
                        "detail": "Camera is not available",
                        "imagePoint": None,
                        "boardMm": None,
                        "score": None,
                    }
                )
                continue
            baseline = detector.get_baseline(camera_id)
            if baseline is None:
                camera_results.append(
                    {
                        "cameraId": camera_id,
                        "status": "missing_baseline",
                        "detail": "Capture a before-throw baseline first",
                        "imagePoint": None,
                        "boardMm": None,
                        "score": None,
                    }
                )
                continue
            frame = camera.read_frame()
            if frame is None:
                camera_results.append(
                    {
                        "cameraId": camera_id,
                        "status": "camera_unavailable",
                        "detail": "Camera has no frame available",
                        "imagePoint": None,
                        "boardMm": None,
                        "score": None,
                    }
                )
                continue

            calibration = calibrations.get(camera_id)
            try:
                candidate = model.predict(baseline, frame)
            except ValueError as error:
                camera_results.append(
                    {
                        "cameraId": camera_id,
                        "status": "model_error",
                        "detail": str(error),
                        "imagePoint": None,
                        "boardMm": None,
                        "score": None,
                    }
                )
                continue

            if candidate is None:
                camera_results.append(
                    {
                        "cameraId": camera_id,
                        "status": "no_candidate",
                        "detail": "No model candidate passed the validation threshold",
                        "imagePoint": None,
                        "boardMm": None,
                        "score": None,
                    }
                )
                continue

            image_point = {
                "x": candidate.image_x,
                "y": candidate.image_y,
            }
            board_point = None
            status = "candidate"
            detail = None
            if calibration is None:
                status = "candidate_uncalibrated"
                detail = "No camera calibration; only image coordinates are available"
            else:
                try:
                    board_point = calibration.project(
                        candidate.image_x,
                        candidate.image_y,
                        image_width=frame.shape[1],
                        image_height=frame.shape[0],
                    )
                except ValueError as error:
                    status = "projection_error"
                    detail = str(error)
            camera_results.append(
                {
                    "cameraId": camera_id,
                    "status": status,
                    "detail": detail,
                    "imagePoint": image_point,
                    "boardMm": board_point,
                    "score": candidate.score,
                }
            )

        return {
            "eventId": str(uuid4()),
            "modelType": "opencv_hog_linear_svm",
            "capturedAt": captured_at,
            "scoreMeaning": "SVM ranking margin, not a probability or confidence",
            "cameras": camera_results,
            "fusion": fuse_board_predictions(camera_results),
            "note": (
                "Camera coordinates are combined only when they agree; no dart "
                "score is calculated, and any combined estimate requires manual review."
            ),
        }

    @app.post("/tip-model/observations", status_code=202)
    def submit_tip_model_observation(
        payload: ObservationSubmissionRequest,
        request: Request,
    ) -> dict[str, object]:
        outbox = getattr(request.app.state, "observation_outbox", None)
        if outbox is None:
            raise HTTPException(
                status_code=503,
                detail="Observation delivery is not initialized",
            )
        prediction = {
            "eventId": payload.eventId,
            "modelType": payload.modelType,
            "capturedAt": payload.capturedAt.isoformat(),
            "cameras": [camera.model_dump() for camera in payload.cameras],
            "fusion": payload.fusion.model_dump(),
        }
        try:
            observation = build_vision_observation(prediction)
            queued = outbox.enqueue(observation)
            delivery = outbox.deliver(str(queued["eventId"]))
        except (ValueError, TypeError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        return {
            **delivery,
            "estimate": observation["estimate"],
        }

    @app.get("/backend/outbox")
    def list_backend_outbox(request: Request) -> dict[str, object]:
        outbox = getattr(request.app.state, "observation_outbox", None)
        if outbox is None:
            raise HTTPException(
                status_code=503,
                detail="Observation delivery is not initialized",
            )
        return {"items": outbox.pending()}

    @app.post("/backend/outbox/{event_id}/retry")
    def retry_backend_observation(event_id: str, request: Request) -> dict[str, object]:
        outbox = getattr(request.app.state, "observation_outbox", None)
        if outbox is None:
            raise HTTPException(
                status_code=503,
                detail="Observation delivery is not initialized",
            )
        try:
            return outbox.deliver(event_id)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @app.post("/cameras/{camera_id}/baseline", status_code=201)
    def capture_baseline(camera_id: int, request: Request) -> dict[str, object]:
        camera = request.app.state.cameras.get(camera_id)
        if camera is None:
            raise HTTPException(status_code=404, detail="Unknown camera index")
        frame = camera.read_frame()
        if frame is None:
            raise HTTPException(status_code=503, detail="Camera has no frame available")
        request.app.state.detector.set_baseline(camera_id, frame)
        return {"cameraId": camera_id, "baselineCaptured": True}

    @app.post("/cameras/baseline", status_code=201)
    def capture_all_baselines(request: Request) -> dict[str, object]:
        cameras = request.app.state.cameras
        camera_ids = cameras.camera_ids()
        if not camera_ids:
            raise HTTPException(status_code=503, detail="No cameras are configured")

        frames = {}
        unavailable = []
        for camera_id in camera_ids:
            camera = cameras.get(camera_id)
            frame = None if camera is None else camera.read_frame()
            if frame is None:
                unavailable.append(camera_id)
            else:
                frames[camera_id] = frame

        if unavailable:
            failed_ids = ", ".join(str(camera_id) for camera_id in unavailable)
            raise HTTPException(
                status_code=503,
                detail=(
                    f"No frame available from camera(s) {failed_ids}; "
                    "no baselines were changed"
                ),
            )

        request.app.state.detector.set_baselines(frames)
        return {
            "baselineCaptured": True,
            "cameraIds": list(camera_ids),
            "cameraCount": len(camera_ids),
        }

    @app.post("/test-fixtures/{fixture_name}", status_code=201)
    def start_test_fixture(
        fixture_name: str,
        payload: TestFixtureStartRequest,
        request: Request,
    ) -> dict[str, object]:
        cameras = request.app.state.cameras
        calibrations = request.app.state.calibrations
        camera_ids = cameras.camera_ids()
        frames = {}
        camera_calibrations = {}
        unavailable = []
        uncalibrated = []
        for camera_id in camera_ids:
            camera = cameras.get(camera_id)
            frame = None if camera is None else camera.read_frame()
            calibration = calibrations.get(camera_id)
            if frame is None:
                unavailable.append(camera_id)
            elif calibration is None:
                uncalibrated.append(camera_id)
            else:
                frames[camera_id] = frame
                camera_calibrations[camera_id] = calibration

        if unavailable or uncalibrated or len(camera_ids) == 0:
            details = []
            if not camera_ids:
                details.append("no cameras are configured")
            if unavailable:
                details.append(f"no frame from camera(s) {', '.join(map(str, unavailable))}")
            if uncalibrated:
                details.append(f"no calibration for camera(s) {', '.join(map(str, uncalibrated))}")
            raise HTTPException(
                status_code=503 if unavailable or not camera_ids else 409,
                detail="Cannot start fixture recording: " + "; ".join(details),
            )

        try:
            camera_ids = request.app.state.fixture_recorder.start(
                name=fixture_name,
                description=payload.description,
                maximum_tip_error_mm=payload.maximumTipErrorMm,
                camera_ids=camera_ids,
                frames=frames,
                calibrations=camera_calibrations,
            )
        except FileExistsError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except OSError as error:
            logger.exception("Could not start test fixture %s", fixture_name)
            raise HTTPException(status_code=500, detail="Could not start fixture recording") from error

        return {
            "started": True,
            "fixtureName": fixture_name,
            "cameraIds": camera_ids,
            "maximumDarts": 3,
            "emptySnapshotUrls": {
                str(camera_id): f"/test-fixtures/{fixture_name}/snapshots/empty/{camera_id}"
                for camera_id in camera_ids
            },
        }

    @app.post("/test-fixtures/{fixture_name}/capture")
    def capture_fixture_dart(fixture_name: str, request: Request) -> dict[str, object]:
        cameras = request.app.state.cameras
        camera_ids = cameras.camera_ids()
        frames = {}
        unavailable = []
        for camera_id in camera_ids:
            camera = cameras.get(camera_id)
            frame = None if camera is None else camera.read_frame()
            if frame is None:
                unavailable.append(camera_id)
            else:
                frames[camera_id] = frame
        if unavailable:
            failed_ids = ", ".join(str(camera_id) for camera_id in unavailable)
            raise HTTPException(
                status_code=503,
                detail=f"No frame available from camera(s) {failed_ids}; dart was not captured",
            )
        try:
            result = request.app.state.fixture_recorder.capture(fixture_name, frames)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        model = getattr(request.app.state, "tip_model", None)
        result["positionSuggestion"] = (
            request.app.state.fixture_recorder.suggest_position(
                fixture_name,
                None if model is None else model.predict,
            )
        )
        result["snapshotUrls"] = {
            str(camera_id): f"/test-fixtures/{fixture_name}/snapshots/latest/{camera_id}"
            for camera_id in camera_ids
        }
        return result

    @app.post("/test-fixtures/{fixture_name}/negative")
    def capture_fixture_negative(
        fixture_name: str,
        request: Request,
    ) -> dict[str, object]:
        cameras = request.app.state.cameras
        camera_ids = cameras.camera_ids()
        frames = {}
        unavailable = []
        for camera_id in camera_ids:
            camera = cameras.get(camera_id)
            frame = None if camera is None else camera.read_frame()
            if frame is None:
                unavailable.append(camera_id)
            else:
                frames[camera_id] = frame
        if unavailable:
            failed_ids = ", ".join(str(camera_id) for camera_id in unavailable)
            raise HTTPException(
                status_code=503,
                detail=f"No frame available from camera(s) {failed_ids}; sample was not captured",
            )
        try:
            result = request.app.state.fixture_recorder.capture_negative(
                fixture_name,
                frames,
            )
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except OSError as error:
            logger.exception("Could not save no-dart sample for fixture %s", fixture_name)
            raise HTTPException(status_code=500, detail="Could not save no-dart sample") from error
        result["snapshotUrls"] = {
            str(camera_id): f"/test-fixtures/{fixture_name}/snapshots/latest/{camera_id}"
            for camera_id in camera_ids
        }
        return result

    @app.get("/test-fixtures/{fixture_name}/snapshots/{stage}/{camera_id}")
    def fixture_snapshot(
        fixture_name: str,
        stage: str,
        camera_id: int,
        request: Request,
    ) -> Response:
        try:
            image = request.app.state.fixture_recorder.get_snapshot(
                fixture_name,
                camera_id,
                stage,
            )
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except OSError as error:
            raise HTTPException(status_code=500, detail="Could not read fixture snapshot") from error
        return Response(content=image, media_type="image/jpeg")

    @app.post("/test-fixtures/{fixture_name}/label")
    def label_fixture_dart(
        fixture_name: str,
        payload: TestFixtureLabelRequest,
        request: Request,
    ) -> dict[str, object]:
        if not math.isfinite(payload.image.x) or not math.isfinite(payload.image.y):
            raise HTTPException(status_code=422, detail="Image point coordinates must be finite")
        try:
            result = request.app.state.fixture_recorder.label(
                fixture_name,
                payload.cameraId,
                payload.image.x,
                payload.image.y,
            )
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except OSError as error:
            logger.exception("Could not save dart label for fixture %s", fixture_name)
            raise HTTPException(status_code=500, detail="Could not save dart label") from error
        result["snapshotUrls"] = {
            str(camera_id): f"/test-fixtures/{fixture_name}/snapshots/latest/{camera_id}"
            for camera_id in result["cameraIds"]
        }
        return result

    @app.post("/test-fixtures/{fixture_name}/label-board")
    def label_fixture_dart_on_board(
        fixture_name: str,
        payload: TestFixtureBoardLabelRequest,
        request: Request,
    ) -> dict[str, object]:
        target = payload.targetBoardMm
        if not math.isfinite(target.x) or not math.isfinite(target.y):
            raise HTTPException(status_code=422, detail="Board point coordinates must be finite")
        try:
            result = request.app.state.fixture_recorder.label_board(
                fixture_name,
                target.x,
                target.y,
                payload.viewVisibility,
                payload.labelSource,
                (
                    None
                    if payload.flightImagePointsPx is None
                    else {
                        camera_id: (
                            None
                            if point is None
                            else {"x": point.x, "y": point.y}
                        )
                        for camera_id, point in payload.flightImagePointsPx.items()
                    }
                ),
                (
                    None
                    if payload.flightImageRegionsPx is None
                    else {
                        camera_id: (
                            None
                            if region is None
                            else {
                                "x": region.x,
                                "y": region.y,
                                "width": region.width,
                                "height": region.height,
                            }
                        )
                        for camera_id, region in payload.flightImageRegionsPx.items()
                    }
                ),
            )
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except OSError as error:
            logger.exception("Could not save board impact label for fixture %s", fixture_name)
            raise HTTPException(status_code=500, detail="Could not save board impact label") from error
        result["snapshotUrls"] = {
            str(camera_id): f"/test-fixtures/{fixture_name}/snapshots/latest/{camera_id}"
            for camera_id in result["cameraIds"]
        }
        return result

    @app.post("/test-fixtures/{fixture_name}/finish")
    def finish_test_fixture(fixture_name: str, request: Request) -> dict[str, object]:
        try:
            return request.app.state.fixture_recorder.finish(fixture_name)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except FileExistsError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except OSError as error:
            logger.exception("Could not finish test fixture %s", fixture_name)
            raise HTTPException(status_code=500, detail="Could not finish fixture recording") from error

    @app.get("/cameras/{camera_id}/changes")
    def changed_regions(camera_id: int, request: Request) -> dict[str, object]:
        camera = request.app.state.cameras.get(camera_id)
        if camera is None:
            raise HTTPException(status_code=404, detail="Unknown camera index")
        frame = camera.read_frame()
        if frame is None:
            raise HTTPException(status_code=503, detail="Camera has no frame available")
        try:
            regions = request.app.state.detector.detect(camera_id, frame)
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        calibration = request.app.state.calibrations.get(camera_id)
        region_results = []
        for region in regions:
            result = vars(region).copy()
            if calibration is None:
                result["boardCenterMm"] = None
            else:
                center_x = region.x + region.width / 2
                center_y = region.y + region.height / 2
                try:
                    result["boardCenterMm"] = calibration.project(
                        center_x,
                        center_y,
                        image_width=frame.shape[1],
                        image_height=frame.shape[0],
                    )
                except ValueError:
                    result["boardCenterMm"] = None
            region_results.append(result)
        return {
            "cameraId": camera_id,
            "regions": region_results,
            "note": (
                "boardCenterMm is the projected bounding-box center, not the "
                "dart entry point or a confirmed score."
            ),
        }

    @app.get("/cameras/{camera_id}/dart-candidates")
    def dart_candidates(camera_id: int, request: Request) -> dict[str, object]:
        camera = request.app.state.cameras.get(camera_id)
        if camera is None:
            raise HTTPException(status_code=404, detail="Unknown camera index")
        frame = camera.read_frame()
        if frame is None:
            raise HTTPException(status_code=503, detail="Camera has no frame available")
        calibration = request.app.state.calibrations.get(camera_id)
        try:
            candidates = request.app.state.detector.detect_dart_tip_candidates(
                camera_id,
                frame,
                project_to_board=(
                    None
                    if calibration is None
                    else lambda x, y: calibration.project(
                        x,
                        y,
                        image_width=frame.shape[1],
                        image_height=frame.shape[0],
                    )
                ),
            )
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

        candidate_results = []
        for candidate in candidates:
            result = {
                "imagePoint": {"x": candidate.image_x, "y": candidate.image_y},
                "region": {
                    "x": candidate.x,
                    "y": candidate.y,
                    "width": candidate.width,
                    "height": candidate.height,
                },
                "lengthPx": candidate.length_px,
                "aspectRatio": candidate.aspect_ratio,
                "taperRatio": candidate.taper_ratio,
                "shapeScore": candidate.shape_score,
                "method": candidate.method,
                "boardMm": None,
            }
            if calibration is not None:
                try:
                    result["boardMm"] = calibration.project(
                        candidate.image_x,
                        candidate.image_y,
                        image_width=frame.shape[1],
                        image_height=frame.shape[0],
                    )
                except ValueError as error:
                    result["boardProjectionError"] = str(error)
            candidate_results.append(result)
        return {
            "cameraId": camera_id,
            "candidates": candidate_results,
            "note": (
                "shaft-line candidates identify changed-supported image lines "
                "crossing the calibrated 180 mm board boundary; tapered-contour "
                "candidates are a fallback. imagePoint is an estimate, not a "
                "verified dart tip, and shapeScore is heuristic."
            ),
        }

    @app.get("/calibrations")
    def list_calibrations(request: Request) -> dict[str, list[int]]:
        return {
            "calibratedCameraIds": request.app.state.calibrations.camera_ids()
        }

    @app.get("/calibrations/{camera_id}")
    def calibration_status(camera_id: int, request: Request) -> dict[str, object]:
        calibration = request.app.state.calibrations.get(camera_id)
        if calibration is None:
            return {"cameraId": camera_id, "calibrated": False}
        return {
            "cameraId": camera_id,
            "calibrated": True,
            "imageWidth": calibration.image_width,
            "imageHeight": calibration.image_height,
            "pointCount": calibration.point_count,
        }

    @app.post("/calibrations/{camera_id}")
    def calibrate_camera(
        camera_id: int,
        payload: CalibrationRequest,
        request: Request,
    ) -> dict[str, object]:
        if request.app.state.cameras.get(camera_id) is None:
            raise HTTPException(status_code=404, detail="Unknown camera index")
        try:
            calibration = request.app.state.calibrations.calibrate(
                camera_id=camera_id,
                image_width=payload.imageWidth,
                image_height=payload.imageHeight,
                image_points=[(point.image.x, point.image.y) for point in payload.points],
                board_points=[(point.board.x, point.board.y) for point in payload.points],
            )
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except OSError as error:
            logger.exception("Could not persist calibration for camera %s", camera_id)
            raise HTTPException(status_code=500, detail="Could not save calibration") from error
        return {
            "cameraId": camera_id,
            "calibrated": True,
            "pointCount": calibration.point_count,
            "imageWidth": calibration.image_width,
            "imageHeight": calibration.image_height,
        }

    @app.post("/calibrations/{camera_id}/project")
    def project_point(
        camera_id: int,
        payload: ProjectionRequest,
        request: Request,
    ) -> dict[str, object]:
        calibration = request.app.state.calibrations.get(camera_id)
        if calibration is None:
            raise HTTPException(status_code=409, detail="Camera is not calibrated")
        try:
            board = calibration.project(
                payload.image.x,
                payload.image.y,
                image_width=payload.imageWidth,
                image_height=payload.imageHeight,
            )
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        return {"cameraId": camera_id, "boardMm": board}

    @app.delete("/calibrations/{camera_id}")
    def delete_calibration(camera_id: int, request: Request) -> dict[str, object]:
        try:
            removed = request.app.state.calibrations.remove(camera_id)
        except OSError as error:
            logger.exception("Could not remove calibration for camera %s", camera_id)
            raise HTTPException(status_code=500, detail="Could not remove calibration") from error
        return {"cameraId": camera_id, "removed": removed}

    return app


app = create_app()
