from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading

import cv2
import numpy as np

from autoscorervision.calibration import CameraCalibration
from autoscorervision.detector import ChangedRegion, FrameChangeDetector


@dataclass
class _FixtureSession:
    name: str
    description: str
    recorded_at_utc: str
    maximum_tip_error_mm: float
    temporary_path: Path
    camera_ids: tuple[int, ...]
    calibrations: dict[int, CameraCalibration]
    empty_frames: dict[int, np.ndarray]
    previous_frames: dict[int, np.ndarray]
    detector: FrameChangeDetector
    darts: list[dict[str, object]]
    negative_transitions: list[dict[str, object]]
    pending_frames: dict[int, np.ndarray] | None = None
    pending_regions: dict[int, list[ChangedRegion]] | None = None


class FixtureRecorder:
    """Records a baseline and up to three manually labeled throw transitions."""

    _MAX_DARTS = 3

    def __init__(self, fixture_root: Path) -> None:
        self._fixture_root = fixture_root
        self._lock = threading.RLock()
        self._sessions: dict[str, _FixtureSession] = {}

    def start(
        self,
        name: str,
        description: str,
        maximum_tip_error_mm: float,
        camera_ids: tuple[int, ...],
        frames: dict[int, np.ndarray],
        calibrations: dict[int, CameraCalibration],
    ) -> list[int]:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", name):
            raise ValueError("Fixture name must be a lowercase slug of 1-48 characters")
        if not description.strip():
            description = "Manually labeled dart throws"
        if len(description) > 200:
            raise ValueError("Description must be at most 200 characters")
        if not np.isfinite(maximum_tip_error_mm) or not 0 < maximum_tip_error_mm <= 200:
            raise ValueError("maximumTipErrorMm must be greater than 0 and at most 200")
        if not camera_ids:
            raise ValueError("No cameras are configured")
        if set(frames) != set(camera_ids) or set(calibrations) != set(camera_ids):
            raise ValueError("Frames and calibrations must be available for every configured camera")
        for camera_id in camera_ids:
            frame = frames[camera_id]
            calibration = calibrations[camera_id]
            if frame.shape[1] != calibration.image_width or frame.shape[0] != calibration.image_height:
                raise ValueError(f"Camera {camera_id} image dimensions differ from its calibration")

        with self._lock:
            if name in self._sessions or (self._fixture_root / name).exists():
                raise FileExistsError("A fixture with that name already exists or is being recorded")

            self._fixture_root.mkdir(parents=True, exist_ok=True)
            temporary_path = Path(
                tempfile.mkdtemp(prefix=f".{name}-pending-", dir=self._fixture_root)
            )
            try:
                empty_path = temporary_path / "empty"
                empty_path.mkdir()
                copied_frames = {
                    camera_id: frame.copy()
                    for camera_id, frame in frames.items()
                }
                for camera_id, frame in copied_frames.items():
                    self._write_jpeg(empty_path / f"camera-{camera_id}.jpg", frame)
            except OSError:
                shutil.rmtree(temporary_path, ignore_errors=True)
                raise

            detector = FrameChangeDetector()
            detector.set_baselines(copied_frames)
            self._sessions[name] = _FixtureSession(
                name=name,
                description=description,
                recorded_at_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                maximum_tip_error_mm=maximum_tip_error_mm,
                temporary_path=temporary_path,
                camera_ids=camera_ids,
                calibrations=calibrations.copy(),
                empty_frames=copied_frames,
                previous_frames=copied_frames,
                detector=detector,
                darts=[],
                negative_transitions=[],
            )
            return list(camera_ids)

    def capture(self, name: str, frames: dict[int, np.ndarray]) -> dict[str, object]:
        with self._lock:
            session = self._get_session(name)
            if session.pending_frames is not None:
                raise RuntimeError("Label or discard the current captured dart before capturing another")
            if len(session.darts) >= self._MAX_DARTS:
                raise RuntimeError("A fixture can contain at most three darts")
            if set(frames) != set(session.camera_ids):
                raise ValueError("A frame is required from every fixture camera")

            copied_frames = {
                camera_id: frame.copy()
                for camera_id, frame in frames.items()
            }
            regions = {}
            for camera_id in session.camera_ids:
                frame = copied_frames[camera_id]
                previous = session.previous_frames[camera_id]
                if frame.shape[:2] != previous.shape[:2]:
                    raise ValueError(f"Camera {camera_id} image dimensions changed during recording")
                regions[camera_id] = session.detector.detect(camera_id, frame)

            session.pending_frames = copied_frames
            session.pending_regions = regions
            return {
                "dartIndex": len(session.darts) + 1,
                "cameraIds": list(session.camera_ids),
                "changedRegionCounts": {
                    str(camera_id): len(regions[camera_id])
                    for camera_id in session.camera_ids
                },
                "maximumDarts": self._MAX_DARTS,
            }

    def label(
        self,
        name: str,
        camera_id: int,
        image_x: float,
        image_y: float,
    ) -> dict[str, object]:
        with self._lock:
            session = self._get_session(name)
            self._require_pending_dart(session)
            if camera_id not in session.camera_ids:
                raise ValueError(f"Camera {camera_id} is not part of this fixture")

            calibration = session.calibrations[camera_id]
            board_point = calibration.project(
                image_x,
                image_y,
                image_width=session.pending_frames[camera_id].shape[1],
                image_height=session.pending_frames[camera_id].shape[0],
            )
            return self._save_dart_label(
                session,
                board_point,
                label_source="camera_projection",
                camera_id=camera_id,
                image_point={"x": image_x, "y": image_y},
            )

    def label_board(
        self,
        name: str,
        board_x: float,
        board_y: float,
        view_visibility: dict[int, bool],
    ) -> dict[str, object]:
        with self._lock:
            session = self._get_session(name)
            self._require_pending_dart(session)
            if not np.isfinite(board_x) or not np.isfinite(board_y):
                raise ValueError("Board point coordinates must be finite")
            if np.hypot(board_x, board_y) > 170:
                raise ValueError("Board point must be on the scoring surface")
            if set(view_visibility) != set(session.camera_ids):
                raise ValueError("Review dart visibility in every camera before saving")
            if any(type(visible) is not bool for visible in view_visibility.values()):
                raise ValueError("Camera visibility values must be true or false")
            return self._save_dart_label(
                session,
                {"x": board_x, "y": board_y},
                label_source="manual_board",
                view_visibility=view_visibility,
            )

    def _save_dart_label(
        self,
        session: _FixtureSession,
        board_point: dict[str, float],
        label_source: str,
        camera_id: int | None = None,
        image_point: dict[str, float] | None = None,
        view_visibility: dict[int, bool] | None = None,
    ) -> dict[str, object]:
        dart_index = len(session.darts) + 1
        dart_name = f"dart-{dart_index:02d}"
        destination = session.temporary_path / dart_name
        dart_record: dict[str, object] = {
            "dartIndex": dart_index,
            "targetBoardMm": board_point,
            "labelSource": label_source,
            "views": [
                {
                    "cameraId": fixture_camera_id,
                    "beforeImage": f"{dart_name}/before/camera-{fixture_camera_id}.jpg",
                    "afterImage": f"{dart_name}/after/camera-{fixture_camera_id}.jpg",
                    **(
                        {"tipVisible": view_visibility[fixture_camera_id]}
                        if view_visibility is not None
                        else {}
                    ),
                    "changeRegions": [
                        [region.x, region.y, region.width, region.height]
                        for region in session.pending_regions[fixture_camera_id]
                    ],
                }
                for fixture_camera_id in session.camera_ids
            ],
        }
        if camera_id is not None and image_point is not None:
            dart_record["labeledCameraId"] = camera_id
            dart_record["labeledImagePoint"] = image_point

        with tempfile.TemporaryDirectory(
            dir=session.temporary_path,
            prefix=f".{dart_name}-",
        ) as staged_directory:
            staged_path = Path(staged_directory)
            before_directory = staged_path / "before"
            after_directory = staged_path / "after"
            before_directory.mkdir()
            after_directory.mkdir()
            for fixture_camera_id in session.camera_ids:
                filename = f"camera-{fixture_camera_id}.jpg"
                self._write_jpeg(
                    before_directory / filename,
                    session.previous_frames[fixture_camera_id],
                )
                self._write_jpeg(
                    after_directory / filename,
                    session.pending_frames[fixture_camera_id],
                )
            (staged_path / "label.json").write_text(
                json.dumps(dart_record, indent=2),
                encoding="utf-8",
            )
            os.replace(staged_path, destination)

        session.darts.append(dart_record)
        session.previous_frames = session.pending_frames
        session.detector.set_baselines(session.pending_frames)
        session.pending_frames = None
        session.pending_regions = None
        return {
            "dartIndex": dart_index,
            "targetBoardMm": board_point,
            "cameraIds": list(session.camera_ids),
            "canAddAnother": dart_index < self._MAX_DARTS,
        }

    @staticmethod
    def _require_pending_dart(session: _FixtureSession) -> None:
        if session.pending_frames is None or session.pending_regions is None:
            raise RuntimeError("Capture the dart after the throw before labeling its impact")

    def capture_negative(
        self,
        name: str,
        frames: dict[int, np.ndarray],
    ) -> dict[str, object]:
        with self._lock:
            session = self._get_session(name)
            if session.pending_frames is not None:
                raise RuntimeError("Label the captured dart before recording a no-dart sample")
            if set(frames) != set(session.camera_ids):
                raise ValueError("A frame is required from every fixture camera")

            copied_frames = {
                camera_id: frame.copy()
                for camera_id, frame in frames.items()
            }
            regions = {}
            for camera_id in session.camera_ids:
                frame = copied_frames[camera_id]
                previous = session.previous_frames[camera_id]
                if frame.shape[:2] != previous.shape[:2]:
                    raise ValueError(f"Camera {camera_id} image dimensions changed during recording")
                regions[camera_id] = session.detector.detect(camera_id, frame)

            sample_index = len(session.negative_transitions) + 1
            sample_name = f"negative-{sample_index:02d}"
            destination = session.temporary_path / sample_name
            record = {
                "sampleIndex": sample_index,
                "label": "no_new_dart",
                "views": [
                    {
                        "cameraId": camera_id,
                        "beforeImage": f"{sample_name}/before/camera-{camera_id}.jpg",
                        "afterImage": f"{sample_name}/after/camera-{camera_id}.jpg",
                        "changeRegions": [
                            [region.x, region.y, region.width, region.height]
                            for region in regions[camera_id]
                        ],
                    }
                    for camera_id in session.camera_ids
                ],
            }

            with tempfile.TemporaryDirectory(
                dir=session.temporary_path,
                prefix=f".{sample_name}-",
            ) as staged_directory:
                staged_path = Path(staged_directory)
                before_directory = staged_path / "before"
                after_directory = staged_path / "after"
                before_directory.mkdir()
                after_directory.mkdir()
                for camera_id in session.camera_ids:
                    filename = f"camera-{camera_id}.jpg"
                    self._write_jpeg(
                        before_directory / filename,
                        session.previous_frames[camera_id],
                    )
                    self._write_jpeg(
                        after_directory / filename,
                        copied_frames[camera_id],
                    )
                (staged_path / "label.json").write_text(
                    json.dumps(record, indent=2),
                    encoding="utf-8",
                )
                os.replace(staged_path, destination)

            session.negative_transitions.append(record)
            session.previous_frames = copied_frames
            session.detector.set_baselines(copied_frames)
            return {
                "sampleIndex": sample_index,
                "cameraIds": list(session.camera_ids),
                "changedRegionCounts": {
                    str(camera_id): len(regions[camera_id])
                    for camera_id in session.camera_ids
                },
            }

    def get_snapshot(self, name: str, camera_id: int, stage: str) -> bytes:
        with self._lock:
            session = self._get_session(name)
            if camera_id not in session.camera_ids:
                raise ValueError(f"Camera {camera_id} is not part of this fixture")
            if stage == "empty":
                frame = session.empty_frames[camera_id]
            elif stage == "latest":
                frame = (
                    session.pending_frames[camera_id]
                    if session.pending_frames is not None
                    else session.previous_frames[camera_id]
                )
            else:
                raise ValueError("Snapshot stage must be 'empty' or 'latest'")
            ok, encoded = cv2.imencode(".jpg", frame)
            if not ok:
                raise OSError(f"Could not encode camera {camera_id} fixture snapshot")
            return encoded.tobytes()

    def finish(self, name: str) -> dict[str, object]:
        with self._lock:
            session = self._get_session(name)
            if session.pending_frames is not None:
                raise RuntimeError("Label the captured dart before finishing the fixture")
            destination = self._fixture_root / name
            if destination.exists():
                raise FileExistsError("A fixture with that name already exists")

            manifest = {
                "formatVersion": 2,
                "description": session.description,
                "recordedAtUtc": session.recorded_at_utc,
                "provenance": (
                    "Recorded with the guided fixture workflow. Every transition "
                    "has per-camera before/after images. Each dart's labelSource "
                    "identifies how its manually supplied board coordinate was obtained."
                ),
                "maximumTipErrorMm": session.maximum_tip_error_mm,
                "negativeTransitions": session.negative_transitions,
                "emptyBoardImages": {
                    str(camera_id): f"empty/camera-{camera_id}.jpg"
                    for camera_id in session.camera_ids
                },
                "cameras": [
                    {
                        "cameraId": camera_id,
                        "imageWidth": session.calibrations[camera_id].image_width,
                        "imageHeight": session.calibrations[camera_id].image_height,
                        "homography": session.calibrations[camera_id].homography.tolist(),
                    }
                    for camera_id in session.camera_ids
                ],
                "darts": session.darts,
            }
            (session.temporary_path / "manifest.json").write_text(
                json.dumps(manifest, indent=2),
                encoding="utf-8",
            )
            os.replace(session.temporary_path, destination)
            del self._sessions[name]
            return {
                "fixtureName": name,
                "folder": str(destination),
                "cameraIds": list(session.camera_ids),
                "dartCount": len(session.darts),
                "negativeTransitionCount": len(session.negative_transitions),
                "manifestPath": str(destination / "manifest.json"),
            }

    def _get_session(self, name: str) -> _FixtureSession:
        session = self._sessions.get(name)
        if session is None:
            raise KeyError("No active fixture recording with that name")
        return session

    @staticmethod
    def _write_jpeg(path: Path, frame: np.ndarray) -> None:
        ok, encoded = cv2.imencode(".jpg", frame)
        if not ok:
            raise OSError(f"Could not encode fixture image: {path.name}")
        path.write_bytes(encoded.tobytes())
