from dataclasses import dataclass
import math
import os
from pathlib import Path
from urllib.parse import urlparse


def _default_calibration_path() -> Path:
    local_app_data = Path(os.getenv("LOCALAPPDATA") or Path.home())
    return local_app_data / "AutoScorer" / "Vision" / "calibrations.json"


def _default_test_fixture_path() -> Path:
    return Path(__file__).resolve().parents[2] / "tests" / "fixtures"


def _default_tip_model_path() -> Path:
    local_app_data = Path(os.getenv("LOCALAPPDATA") or Path.home())
    return (
        local_app_data
        / "AutoScorer"
        / "Vision"
        / "Models"
        / "dart-tip-prototype"
    )


def _default_observation_outbox_path() -> Path:
    local_app_data = Path(os.getenv("LOCALAPPDATA") or Path.home())
    return (
        local_app_data
        / "AutoScorer"
        / "Vision"
        / "observation-outbox.sqlite3"
    )


@dataclass(frozen=True)
class Settings:
    camera_indices: tuple[int, ...] = (1, 2, 3)
    host: str = "127.0.0.1"
    port: int = 8765
    frame_width: int = 1280
    frame_height: int = 720
    reconnect_delay_seconds: float = 2.0
    calibration_path: Path = _default_calibration_path()
    test_fixture_path: Path = _default_test_fixture_path()
    tip_model_path: Path = _default_tip_model_path()
    backend_url: str = "http://127.0.0.1:8080"
    observation_outbox_path: Path = _default_observation_outbox_path()
    backend_timeout_seconds: float = 3.0

    @classmethod
    def from_environment(cls) -> "Settings":
        indices = tuple(
            int(value.strip())
            for value in os.getenv("AUTOSCORER_CAMERA_INDICES", "1,2,3").split(",")
            if value.strip()
        )
        if not indices or any(index < 0 for index in indices):
            raise ValueError("AUTOSCORER_CAMERA_INDICES must contain non-negative indexes")

        port = int(os.getenv("AUTOSCORER_PORT", "8765"))
        if not 1 <= port <= 65535:
            raise ValueError("AUTOSCORER_PORT must be between 1 and 65535")

        calibration_path = Path(
            os.getenv(
                "AUTOSCORER_CALIBRATION_PATH",
                str(_default_calibration_path()),
            )
        )
        test_fixture_path = Path(
            os.getenv(
                "AUTOSCORER_TEST_FIXTURE_PATH",
                str(_default_test_fixture_path()),
            )
        )
        tip_model_path = Path(
            os.getenv(
                "AUTOSCORER_TIP_MODEL_PATH",
                str(_default_tip_model_path()),
            )
        )
        backend_url = os.getenv(
            "AUTOSCORER_BACKEND_URL",
            "http://127.0.0.1:8080",
        ).rstrip("/")
        parsed_backend_url = urlparse(backend_url)
        if (
            parsed_backend_url.scheme not in ("http", "https")
            or not parsed_backend_url.netloc
            or parsed_backend_url.query
            or parsed_backend_url.fragment
        ):
            raise ValueError("AUTOSCORER_BACKEND_URL must be an HTTP(S) base URL")

        observation_outbox_path = Path(
            os.getenv(
                "AUTOSCORER_OUTBOX_PATH",
                str(_default_observation_outbox_path()),
            )
        )
        backend_timeout_seconds = float(
            os.getenv("AUTOSCORER_BACKEND_TIMEOUT_SECONDS", "3.0")
        )
        if not math.isfinite(backend_timeout_seconds) or backend_timeout_seconds <= 0:
            raise ValueError(
                "AUTOSCORER_BACKEND_TIMEOUT_SECONDS must be a positive finite number"
            )

        return cls(
            camera_indices=indices,
            host=os.getenv("AUTOSCORER_HOST", "127.0.0.1"),
            port=port,
            calibration_path=calibration_path,
            test_fixture_path=test_fixture_path,
            tip_model_path=tip_model_path,
            backend_url=backend_url,
            observation_outbox_path=observation_outbox_path,
            backend_timeout_seconds=backend_timeout_seconds,
        )
