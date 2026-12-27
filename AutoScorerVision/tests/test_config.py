from pathlib import Path
import unittest
from unittest.mock import patch

from autoscorervision.config import Settings


class SettingsTests(unittest.TestCase):
    def test_defaults_to_external_camera_indexes(self) -> None:
        with patch.dict("os.environ", {"LOCALAPPDATA": "C:\\Temp"}, clear=True):
            settings = Settings.from_environment()

        self.assertEqual(settings.camera_indices, (1, 2, 3))

    def test_camera_indexes_can_be_overridden(self) -> None:
        with patch.dict("os.environ", {"AUTOSCORER_CAMERA_INDICES": "2,4,5"}):
            settings = Settings.from_environment()

        self.assertEqual(settings.camera_indices, (2, 4, 5))

    def test_test_fixture_path_can_be_overridden(self) -> None:
        with patch.dict("os.environ", {"AUTOSCORER_TEST_FIXTURE_PATH": "C:\\Temp\\fixtures"}):
            settings = Settings.from_environment()

        self.assertEqual(settings.test_fixture_path, Path("C:\\Temp\\fixtures"))

    def test_tip_model_path_can_be_overridden(self) -> None:
        with patch.dict(
            "os.environ",
            {"AUTOSCORER_TIP_MODEL_PATH": "C:\\Temp\\tip-model"},
        ):
            settings = Settings.from_environment()

        self.assertEqual(settings.tip_model_path, Path("C:\\Temp\\tip-model"))

    def test_backend_delivery_settings_can_be_overridden(self) -> None:
        with patch.dict(
            "os.environ",
            {
                "AUTOSCORER_BACKEND_URL": "http://localhost:9000/",
                "AUTOSCORER_OUTBOX_PATH": "C:\\Temp\\observations.sqlite3",
                "AUTOSCORER_BACKEND_TIMEOUT_SECONDS": "5.5",
            },
        ):
            settings = Settings.from_environment()

        self.assertEqual(settings.backend_url, "http://localhost:9000")
        self.assertEqual(
            settings.observation_outbox_path,
            Path("C:\\Temp\\observations.sqlite3"),
        )
        self.assertEqual(settings.backend_timeout_seconds, 5.5)

    def test_invalid_backend_url_is_rejected(self) -> None:
        with patch.dict("os.environ", {"AUTOSCORER_BACKEND_URL": "ftp://localhost"}):
            with self.assertRaisesRegex(ValueError, "HTTP\\(S\\) base URL"):
                Settings.from_environment()

    def test_nonpositive_backend_timeout_is_rejected(self) -> None:
        with patch.dict(
            "os.environ",
            {"AUTOSCORER_BACKEND_TIMEOUT_SECONDS": "0"},
        ):
            with self.assertRaisesRegex(ValueError, "positive finite number"):
                Settings.from_environment()


if __name__ == "__main__":
    unittest.main()
