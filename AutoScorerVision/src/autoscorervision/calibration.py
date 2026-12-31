import json
import os
from dataclasses import dataclass, replace
from pathlib import Path
import tempfile
import threading

import cv2
import numpy as np

from autoscorervision.camera_identity import decode_fingerprint, encode_fingerprint


@dataclass(frozen=True)
class CameraCalibration:
    image_width: int
    image_height: int
    homography: np.ndarray
    point_count: int
    # Small view fingerprint used to recognize the camera after re-enumeration.
    fingerprint: np.ndarray | None = None
    # RMS fit residual in mm; None when 4 points fit exactly and say nothing.
    rms_error_mm: float | None = None

    def project(
        self,
        image_x: float,
        image_y: float,
        image_width: int | None = None,
        image_height: int | None = None,
    ) -> dict[str, float]:
        if (
            (image_width is None) != (image_height is None)
            or (image_width is not None and image_width != self.image_width)
            or (image_height is not None and image_height != self.image_height)
        ):
            raise ValueError("Image dimensions differ from the calibration")
        if not 0 <= image_x < self.image_width or not 0 <= image_y < self.image_height:
            raise ValueError("Image point is outside the calibrated image")

        point = np.array([image_x, image_y, 1.0], dtype=np.float64)
        projected = self.homography @ point
        if abs(projected[2]) < 1e-10:
            raise ValueError("Image point cannot be projected by this calibration")
        return {
            "x": float(projected[0] / projected[2]),
            "y": float(projected[1] / projected[2]),
        }


class CalibrationStore:
    """Persists one image-to-board-plane homography per camera."""

    _FORMAT_VERSION = 2
    _SUPPORTED_VERSIONS = (1, 2)

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.RLock()
        self._calibrations = self._load()

    def camera_ids(self) -> tuple[int, ...]:
        with self._lock:
            return tuple(sorted(self._calibrations))

    def get(self, camera_id: int) -> CameraCalibration | None:
        with self._lock:
            return self._calibrations.get(camera_id)

    def fingerprints(self) -> dict[int, np.ndarray | None]:
        with self._lock:
            return {
                camera_id: calibration.fingerprint
                for camera_id, calibration in self._calibrations.items()
            }

    def set_fingerprint(self, camera_id: int, fingerprint: np.ndarray) -> None:
        with self._lock:
            previous = self._calibrations.get(camera_id)
            if previous is None:
                raise ValueError("Camera is not calibrated")
            self._calibrations[camera_id] = replace(previous, fingerprint=fingerprint)
            try:
                self._save()
            except OSError:
                self._calibrations[camera_id] = previous
                raise

    def calibrate(
        self,
        camera_id: int,
        image_width: int,
        image_height: int,
        image_points: list[tuple[float, float]],
        board_points: list[tuple[float, float]],
        fingerprint: np.ndarray | None = None,
    ) -> CameraCalibration:
        if image_width <= 0 or image_height <= 0:
            raise ValueError("Image dimensions must be positive")
        if len(image_points) < 4 or len(image_points) != len(board_points):
            raise ValueError("Provide at least four matching image and board points")
        if any(
            not np.isfinite(value)
            for point in (*image_points, *board_points)
            for value in point
        ):
            raise ValueError("Calibration points must contain finite coordinates")
        if any(
            not 0 <= x < image_width or not 0 <= y < image_height
            for x, y in image_points
        ):
            raise ValueError("An image point is outside the supplied image dimensions")

        source = np.asarray(image_points, dtype=np.float64)
        target = np.asarray(board_points, dtype=np.float64)
        if np.linalg.matrix_rank(np.column_stack((source, np.ones(len(source))))) < 3:
            raise ValueError("Image calibration points must not all be collinear")
        if np.linalg.matrix_rank(np.column_stack((target, np.ones(len(target))))) < 3:
            raise ValueError("Board calibration points must not all be collinear")

        try:
            homography, _ = cv2.findHomography(source, target, method=0)
        except cv2.error as error:
            raise ValueError("Could not calculate a board-plane calibration") from error
        if homography is None or not np.isfinite(homography).all():
            raise ValueError("Could not calculate a board-plane calibration")
        if np.linalg.matrix_rank(homography) < 3:
            raise ValueError("Calibration produced a singular transformation")

        rms_error_mm = None
        if len(image_points) > 4:
            projected = np.column_stack((source, np.ones(len(source)))) @ homography.T
            projected = projected[:, :2] / projected[:, 2:3]
            rms_error_mm = float(np.sqrt(np.mean(np.sum((projected - target) ** 2, axis=1))))

        calibration = CameraCalibration(
            image_width=image_width,
            image_height=image_height,
            homography=homography,
            point_count=len(image_points),
            fingerprint=fingerprint,
            rms_error_mm=rms_error_mm,
        )
        with self._lock:
            previous = self._calibrations.get(camera_id)
            self._calibrations[camera_id] = calibration
            try:
                self._save()
            except OSError:
                if previous is None:
                    del self._calibrations[camera_id]
                else:
                    self._calibrations[camera_id] = previous
                raise
        return calibration

    def remove(self, camera_id: int) -> bool:
        with self._lock:
            previous = self._calibrations.pop(camera_id, None)
            if previous is None:
                return False
            try:
                self._save()
            except OSError:
                self._calibrations[camera_id] = previous
                raise
            return True

    def _load(self) -> dict[int, CameraCalibration]:
        if not self._path.exists():
            return {}
        try:
            document = json.loads(self._path.read_text(encoding="utf-8"))
            if document.get("version") not in self._SUPPORTED_VERSIONS:
                raise ValueError("Unsupported calibration file version")
            calibrations = {}
            for camera_id, values in document["cameras"].items():
                homography = np.asarray(values["homography"], dtype=np.float64)
                if homography.shape != (3, 3) or not np.isfinite(homography).all():
                    raise ValueError(f"Invalid homography for camera {camera_id}")
                fingerprint = values.get("fingerprint")
                rms_error_mm = values.get("rmsErrorMm")
                calibrations[int(camera_id)] = CameraCalibration(
                    image_width=int(values["imageWidth"]),
                    image_height=int(values["imageHeight"]),
                    homography=homography,
                    point_count=int(values["pointCount"]),
                    fingerprint=None if fingerprint is None else decode_fingerprint(fingerprint),
                    rms_error_mm=None if rms_error_mm is None else float(rms_error_mm),
                )
            return calibrations
        except (KeyError, TypeError, json.JSONDecodeError) as error:
            raise ValueError(f"Invalid calibration file: {self._path}") from error

    def _save(self) -> None:
        cameras = {}
        for camera_id, calibration in sorted(self._calibrations.items()):
            record: dict[str, object] = {
                "imageWidth": calibration.image_width,
                "imageHeight": calibration.image_height,
                "homography": calibration.homography.tolist(),
                "pointCount": calibration.point_count,
            }
            if calibration.fingerprint is not None:
                record["fingerprint"] = encode_fingerprint(calibration.fingerprint)
            if calibration.rms_error_mm is not None:
                record["rmsErrorMm"] = calibration.rms_error_mm
            cameras[str(camera_id)] = record
        document = {"version": self._FORMAT_VERSION, "cameras": cameras}
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self._path.parent,
                prefix=f"{self._path.name}.",
                suffix=".tmp",
                delete=False,
            ) as temporary_file:
                temporary_path = Path(temporary_file.name)
                json.dump(document, temporary_file, indent=2)
            os.replace(temporary_path, self._path)
        finally:
            if temporary_path is not None and temporary_path.exists():
                temporary_path.unlink()
