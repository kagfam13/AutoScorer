import logging
import platform
import threading
import time
from dataclasses import dataclass

import cv2
import numpy as np

from autoscorervision.config import Settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CameraStatus:
    camera_id: int
    connected: bool
    width: int | None
    height: int | None
    last_frame_time: float | None
    error: str | None


@dataclass(frozen=True)
class FrameSnapshot:
    """The newest frame (read-only, not copied) with when it was received."""

    frame: np.ndarray
    captured_at: float  # time.monotonic()
    sequence: int


class CameraWorker:
    def __init__(self, camera_id: int, settings: Settings) -> None:
        self.camera_id = camera_id
        self._settings = settings
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._capture: cv2.VideoCapture | None = None
        self._frame: np.ndarray | None = None
        self._last_frame_time: float | None = None
        self._frame_monotonic = 0.0
        self._sequence = 0
        self._error: str | None = None
        self._connected = False

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._capture_loop,
            name=f"camera-{self.camera_id}",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
        self._release_capture()
        self._thread = None

    def read_frame(self) -> np.ndarray | None:
        with self._lock:
            return None if self._frame is None else self._frame.copy()

    def read_latest(self) -> FrameSnapshot | None:
        with self._lock:
            if self._frame is None:
                return None
            return FrameSnapshot(self._frame, self._frame_monotonic, self._sequence)

    def status(self) -> CameraStatus:
        with self._lock:
            frame = self._frame
            return CameraStatus(
                camera_id=self.camera_id,
                connected=self._connected,
                width=None if frame is None else int(frame.shape[1]),
                height=None if frame is None else int(frame.shape[0]),
                last_frame_time=self._last_frame_time,
                error=self._error,
            )

    def _capture_loop(self) -> None:
        while not self._stop.is_set():
            capture = self._open_capture()
            if capture is None:
                self._stop.wait(self._settings.reconnect_delay_seconds)
                continue

            self._capture = capture
            while not self._stop.is_set():
                ok, frame = capture.read()
                if not ok:
                    with self._lock:
                        self._connected = False
                        self._error = "Camera stopped returning frames"
                    break
                frame.setflags(write=False)
                with self._lock:
                    self._frame = frame
                    self._last_frame_time = time.time()
                    self._frame_monotonic = time.monotonic()
                    self._sequence += 1
                    self._connected = True
                    self._error = None

            self._release_capture()
            if not self._stop.is_set():
                self._stop.wait(self._settings.reconnect_delay_seconds)

    def _open_capture(self) -> cv2.VideoCapture | None:
        backend = cv2.CAP_DSHOW if platform.system() == "Windows" else cv2.CAP_ANY
        capture = cv2.VideoCapture(self.camera_id, backend)
        if not capture.isOpened():
            capture.release()
            with self._lock:
                self._connected = False
                self._error = "Camera could not be opened"
            logger.warning("Could not open camera index %s", self.camera_id)
            return None

        capture.set(cv2.CAP_PROP_FRAME_WIDTH, self._settings.frame_width)
        capture.set(cv2.CAP_PROP_FRAME_HEIGHT, self._settings.frame_height)
        if self._settings.camera_fourcc:
            capture.set(
                cv2.CAP_PROP_FOURCC,
                cv2.VideoWriter_fourcc(*self._settings.camera_fourcc),
            )
        if self._settings.camera_fps:
            capture.set(cv2.CAP_PROP_FPS, self._settings.camera_fps)
        if self._settings.camera_lock_controls:
            logger.info(
                "Camera %s: automatic controls locked: %s",
                self.camera_id,
                self._lock_automatic_controls(capture),
            )
        if self._settings.camera_exposure is not None:
            capture.set(cv2.CAP_PROP_EXPOSURE, self._settings.camera_exposure)
        logger.info("Opened camera index %s", self.camera_id)
        return capture

    @staticmethod
    def _lock_automatic_controls(capture: cv2.VideoCapture) -> dict[str, bool]:
        """Best effort: webcam autofocus and auto exposure shift the image (and the
        calibration) between throws. Whether a driver accepts these is hardware
        specific, so the result per control is reported rather than assumed."""
        requests = {
            "autofocus": (cv2.CAP_PROP_AUTOFOCUS, 0),
            "auto_exposure": (cv2.CAP_PROP_AUTO_EXPOSURE, 0.25),  # DirectShow: manual
            "auto_white_balance": (getattr(cv2, "CAP_PROP_AUTO_WB", None), 0),
        }
        return {
            name: bool(capture.set(prop, value))
            for name, (prop, value) in requests.items()
            if prop is not None
        }

    def _release_capture(self) -> None:
        capture, self._capture = self._capture, None
        if capture is not None:
            capture.release()
        with self._lock:
            self._connected = False


class CameraManager:
    def __init__(self, settings: Settings) -> None:
        self._cameras = {
            camera_id: CameraWorker(camera_id, settings)
            for camera_id in settings.camera_indices
        }

    def start(self) -> None:
        for camera in self._cameras.values():
            camera.start()

    def stop(self) -> None:
        for camera in self._cameras.values():
            camera.stop()

    def camera_ids(self) -> tuple[int, ...]:
        return tuple(self._cameras)

    def get(self, camera_id: int) -> CameraWorker | None:
        return self._cameras.get(camera_id)

    def latest(self, camera_id: int) -> FrameSnapshot | None:
        camera = self._cameras.get(camera_id)
        return None if camera is None else camera.read_latest()
