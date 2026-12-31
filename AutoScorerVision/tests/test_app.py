import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

import numpy as np
from fastapi import HTTPException

from autoscorervision.app import (
    ObservationSubmissionRequest,
    TestFixtureBoardLabelRequest,
    TestFixtureStartRequest,
    create_app,
)
from autoscorervision.backend_client import ObservationOutbox
from autoscorervision.calibration import CalibrationStore
from autoscorervision.config import Settings
from autoscorervision.detector import FrameChangeDetector
from autoscorervision.fixtures import FixtureRecorder
from autoscorervision.tip_model import TipModelCandidate


class FakeCamera:
    def __init__(self, frame: np.ndarray | None) -> None:
        self.frame = frame

    def read_frame(self) -> np.ndarray | None:
        return None if self.frame is None else self.frame.copy()


class FakeCameraManager:
    def __init__(self, cameras: dict[int, FakeCamera]) -> None:
        self.cameras = cameras

    def camera_ids(self) -> tuple[int, ...]:
        return tuple(self.cameras)

    def get(self, camera_id: int) -> FakeCamera | None:
        return self.cameras.get(camera_id)


class FakeTipModel:
    def predict(self, before: np.ndarray, after: np.ndarray) -> TipModelCandidate:
        return TipModelCandidate(image_x=10.0, image_y=12.0, score=1.8)


class CaptureAllBaselinesTests(unittest.TestCase):
    def setUp(self) -> None:
        app = create_app(Settings(calibration_path=Path("unused-calibration.json")))
        route = next(route for route in app.routes if route.path == "/cameras/baseline")
        self.capture_all = route.endpoint
        self.app = app

    def make_request(self, cameras: FakeCameraManager, detector: FrameChangeDetector):
        self.app.state.cameras = cameras
        self.app.state.detector = detector
        return SimpleNamespace(app=self.app)

    def test_captures_baselines_for_all_configured_cameras(self) -> None:
        frames = {
            camera_id: np.full((20, 20), camera_id, dtype=np.uint8)
            for camera_id in (1, 2, 3)
        }
        request = self.make_request(
            FakeCameraManager(
                {camera_id: FakeCamera(frame) for camera_id, frame in frames.items()}
            ),
            FrameChangeDetector(),
        )

        result = self.capture_all(request)

        self.assertEqual(result["cameraIds"], [1, 2, 3])
        self.assertEqual(result["cameraCount"], 3)
        for camera_id, frame in frames.items():
            self.assertEqual(request.app.state.detector.detect(camera_id, frame), [])

    def test_unavailable_camera_leaves_all_baselines_unchanged(self) -> None:
        original = np.zeros((20, 20), dtype=np.uint8)
        detector = FrameChangeDetector()
        detector.set_baseline(1, original)
        cameras = FakeCameraManager(
            {
                1: FakeCamera(np.full((20, 20), 255, dtype=np.uint8)),
                2: FakeCamera(None),
                3: FakeCamera(np.full((20, 20), 255, dtype=np.uint8)),
            }
        )
        request = self.make_request(cameras, detector)

        with self.assertRaises(HTTPException) as error:
            self.capture_all(request)

        self.assertEqual(error.exception.status_code, 503)
        self.assertIn("no baselines were changed", error.exception.detail)
        self.assertEqual(detector.detect(1, original), [])
        self.assertFalse(detector.has_baseline(3))


class TipModelPredictionRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.app = create_app(
            Settings(
                calibration_path=root / "calibrations.json",
                test_fixture_path=root / "fixtures",
            )
        )
        frame = np.zeros((40, 40, 3), dtype=np.uint8)
        self.app.state.cameras = FakeCameraManager(
            {1: FakeCamera(frame), 2: FakeCamera(frame)}
        )
        self.app.state.detector = FrameChangeDetector()
        self.app.state.detector.set_baseline(1, frame)
        self.app.state.calibrations = CalibrationStore(root / "calibrations.json")
        self.app.state.calibrations.calibrate(
            camera_id=1,
            image_width=40,
            image_height=40,
            image_points=[(0, 0), (39, 0), (39, 39), (0, 39)],
            board_points=[(0, 0), (39, 0), (39, 39), (0, 39)],
        )
        self.app.state.tip_model = FakeTipModel()
        self.app.state.tip_model_error = None
        self.request = SimpleNamespace(app=self.app)
        self.routes = {
            route.path: route.endpoint
            for route in self.app.routes
            if hasattr(route, "endpoint")
        }

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_returns_board_coordinates_and_missing_baseline_status(self) -> None:
        result = self.routes["/tip-model/predictions"](self.request)

        self.assertEqual(result["cameras"][0]["status"], "candidate")
        self.assertEqual(result["cameras"][0]["imagePoint"], {"x": 10.0, "y": 12.0})
        self.assertAlmostEqual(result["cameras"][0]["boardMm"]["x"], 10.0)
        self.assertAlmostEqual(result["cameras"][0]["boardMm"]["y"], 12.0)
        self.assertEqual(result["cameras"][0]["score"], 1.8)
        self.assertEqual(result["cameras"][1]["status"], "missing_baseline")
        self.assertEqual(result["fusion"]["status"], "single_view")
        self.assertTrue(result["fusion"]["reviewRequired"])
        self.assertIn("manual review", result["note"])

    def test_reports_unavailable_when_model_is_not_loaded(self) -> None:
        self.app.state.tip_model = None
        self.app.state.tip_model_error = "model file is missing"

        status = self.routes["/tip-model/status"](self.request)
        with self.assertRaises(HTTPException) as error:
            self.routes["/tip-model/predictions"](self.request)

        self.assertFalse(status["ready"])
        self.assertEqual(status["detail"], "model file is missing")
        self.assertEqual(error.exception.status_code, 503)
        self.assertEqual(error.exception.detail, "model file is missing")


class ObservationSubmissionRouteTests(unittest.TestCase):
    def test_submits_the_reviewed_prediction_to_the_persistent_outbox(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            app = create_app(
                Settings(observation_outbox_path=root / "observations.sqlite3")
            )
            sent_payloads: list[dict[str, object]] = []

            def sender(payload: dict[str, object]) -> dict[str, object]:
                sent_payloads.append(payload)
                return {
                    "observationId": "c0f64062-a848-4c15-a750-dad8c8a9c219",
                    "eventId": payload["eventId"],
                    "state": "pending_without_active_game",
                    "duplicate": False,
                    "gameId": None,
                }

            app.state.observation_outbox = ObservationOutbox(
                root / "observations.sqlite3",
                "http://127.0.0.1:8080",
                sender=sender,
            )
            routes = {
                route.path: route.endpoint
                for route in app.routes
                if hasattr(route, "endpoint")
            }
            payload = ObservationSubmissionRequest(
                modelType="opencv_hog_linear_svm",
                capturedAt="2026-02-20T14:30:00+00:00",
                cameras=[
                    {
                        "cameraId": 1,
                        "status": "candidate",
                        "imagePoint": {"x": 10, "y": 12},
                        "boardMm": {"x": 10, "y": 12},
                        "score": 1.8,
                    },
                    {
                        "cameraId": 2,
                        "status": "missing_baseline",
                        "imagePoint": None,
                        "boardMm": None,
                        "score": None,
                    },
                ],
                fusion={
                    "status": "single_view",
                    "boardMm": None,
                    "cameraIds": [1],
                    "outlierCameraIds": [],
                    "maxDisagreementMm": None,
                    "toleranceMm": 25,
                    "reviewRequired": True,
                    "detail": "Only one calibrated camera produced a candidate",
                },
            )

            result = routes["/tip-model/observations"](
                payload,
                SimpleNamespace(app=app),
            )

        self.assertEqual(result["state"], "delivered")
        self.assertEqual(result["backendReceipt"]["eventId"], result["eventId"])
        self.assertEqual(len(sent_payloads), 1)
        observation = sent_payloads[0]
        self.assertEqual(observation["estimate"]["status"], "single_view")
        self.assertIsNone(observation["estimate"]["boardPointMm"])
        self.assertFalse(observation["cameraEvidence"][0]["contributesToEstimate"])
        self.assertTrue(observation["estimate"]["reviewRequired"])


class TestFixtureRoutesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.app = create_app(
            Settings(
                calibration_path=root / "calibrations.json",
                test_fixture_path=root / "fixtures",
            )
        )
        self.camera = FakeCamera(np.zeros((40, 40, 3), dtype=np.uint8))
        self.app.state.cameras = FakeCameraManager({1: self.camera})
        self.app.state.calibrations = CalibrationStore(root / "calibrations.json")
        self.app.state.calibrations.calibrate(
            camera_id=1,
            image_width=40,
            image_height=40,
            image_points=[(0, 0), (39, 0), (39, 39), (0, 39)],
            board_points=[(-100, 100), (100, 100), (100, -100), (-100, -100)],
        )
        self.app.state.fixture_recorder = FixtureRecorder(root / "fixtures")
        self.request = SimpleNamespace(app=self.app)
        self.routes = {
            route.path: route.endpoint
            for route in self.app.routes
            if hasattr(route, "endpoint")
        }

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_board_label_request_accepts_explicitly_unseen_flight(self) -> None:
        payload = TestFixtureBoardLabelRequest(
            targetBoardMm={"x": 0, "y": 50},
            viewVisibility={"1": True},
            flightImagePointsPx={"1": None},
        )

        self.assertEqual(payload.flightImagePointsPx, {1: None})

    def test_records_fixture_through_start_capture_label_and_finish_routes(self) -> None:
        started = self.routes["/test-fixtures/{fixture_name}"](
            "route-test",
            TestFixtureStartRequest(description="Route integration"),
            self.request,
        )
        self.assertEqual(started["cameraIds"], [1])

        negative = self.routes["/test-fixtures/{fixture_name}/negative"](
            "route-test",
            self.request,
        )
        self.assertEqual(negative["sampleIndex"], 1)

        self.camera.frame = np.zeros((40, 40, 3), dtype=np.uint8)
        self.camera.frame[10:20, 10:20] = 255
        captured = self.routes["/test-fixtures/{fixture_name}/capture"](
            "route-test",
            self.request,
        )
        self.assertEqual(captured["dartIndex"], 1)

        labeled = self.routes["/test-fixtures/{fixture_name}/label-board"](
            "route-test",
            TestFixtureBoardLabelRequest(
                targetBoardMm={"x": 0, "y": 175},
                viewVisibility={"1": True},
                flightImageRegionsPx={
                    "1": {"x": 20, "y": 20, "width": 10, "height": 12}
                },
            ),
            self.request,
        )
        self.assertEqual(labeled["dartIndex"], 1)
        self.assertTrue(labeled["isMiss"])
        self.assertEqual(labeled["snapshotUrls"]["1"], "/test-fixtures/route-test/snapshots/latest/1")

        response = self.routes[
            "/test-fixtures/{fixture_name}/snapshots/{stage}/{camera_id}"
        ]("route-test", "empty", 1, self.request)
        self.assertEqual(response.media_type, "image/jpeg")
        self.assertTrue(response.body)

        finished = self.routes["/test-fixtures/{fixture_name}/finish"](
            "route-test",
            self.request,
        )
        self.assertEqual(finished["dartCount"], 1)
        self.assertTrue(Path(finished["manifestPath"]).is_file())
        manifest = json.loads(Path(finished["manifestPath"]).read_text(encoding="utf-8"))
        self.assertEqual(len(manifest["negativeTransitions"]), 1)
        self.assertEqual(
            manifest["darts"][0]["views"][0]["flightImagePointPx"],
            {"x": 25.0, "y": 26.0},
        )
        self.assertEqual(
            manifest["darts"][0]["views"][0]["flightImageRegionPx"],
            {"x": 20.0, "y": 20.0, "width": 10.0, "height": 12.0},
        )

    def test_fixture_capture_returns_a_position_suggestion(self) -> None:
        self.routes["/test-fixtures/{fixture_name}"](
            "suggestion-test",
            TestFixtureStartRequest(description="Model suggestion"),
            self.request,
        )
        self.app.state.tip_model = SimpleNamespace(
            predict=lambda before, after: TipModelCandidate(20, 20, 0.8)
        )
        self.camera.frame[10:20, 10:20] = 255

        captured = self.routes["/test-fixtures/{fixture_name}/capture"](
            "suggestion-test",
            self.request,
        )

        suggestion = captured["positionSuggestion"]
        self.assertEqual(suggestion["status"], "single_view")
        self.assertEqual(suggestion["source"], "single_camera_candidate")
        self.assertIsNotNone(suggestion["boardPointMm"])
        labeled = self.routes["/test-fixtures/{fixture_name}/label-board"](
            "suggestion-test",
            TestFixtureBoardLabelRequest(
                targetBoardMm=suggestion["boardPointMm"],
                viewVisibility={"1": True},
                labelSource="model_confirmed",
            ),
            self.request,
        )
        self.assertEqual(labeled["isMiss"], False)
        finished = self.routes["/test-fixtures/{fixture_name}/finish"](
            "suggestion-test",
            self.request,
        )
        manifest = json.loads(Path(finished["manifestPath"]).read_text(encoding="utf-8"))
        self.assertEqual(manifest["darts"][0]["labelSource"], "model_confirmed")


if __name__ == "__main__":
    unittest.main()
