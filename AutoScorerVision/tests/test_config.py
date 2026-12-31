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

    def test_autopilot_is_on_by_default_and_camera_controls_are_opt_in(self) -> None:
        with patch.dict("os.environ", {"LOCALAPPDATA": "C:\\Temp"}, clear=True):
            settings = Settings.from_environment()

        self.assertTrue(settings.auto_detect)
        self.assertEqual(settings.auto_min_cameras, 2)
        self.assertFalse(settings.camera_lock_controls)
        self.assertIsNone(settings.camera_fourcc)

    def test_autopilot_and_camera_settings_can_be_overridden(self) -> None:
        with patch.dict(
            "os.environ",
            {
                "AUTOSCORER_AUTO_DETECT": "off",
                "AUTOSCORER_AUTO_SETTLE_SECONDS": "1.5",
                "AUTOSCORER_AUTO_ARM_SECONDS": "3",
                "AUTOSCORER_AUTO_MIN_CAMERAS": "3",
                "AUTOSCORER_CAMERA_LOCK": "yes",
                "AUTOSCORER_CAMERA_FOURCC": "MJPG",
                "AUTOSCORER_CAMERA_FPS": "30",
                "AUTOSCORER_CAMERA_EXPOSURE": "-6",
            },
        ):
            settings = Settings.from_environment()

        self.assertFalse(settings.auto_detect)
        self.assertEqual(settings.auto_settle_seconds, 1.5)
        self.assertEqual(settings.auto_arm_seconds, 3.0)
        self.assertEqual(settings.auto_min_cameras, 3)
        self.assertTrue(settings.camera_lock_controls)
        self.assertEqual(settings.camera_fourcc, "MJPG")
        self.assertEqual(settings.camera_fps, 30.0)
        self.assertEqual(settings.camera_exposure, -6.0)

    def test_invalid_autopilot_and_camera_settings_are_rejected(self) -> None:
        for name, value, message in (
            ("AUTOSCORER_AUTO_DETECT", "maybe", "must be 1/0"),
            ("AUTOSCORER_AUTO_SETTLE_SECONDS", "0.01", "between"),
            ("AUTOSCORER_AUTO_ARM_SECONDS", "nan", "finite"),
            ("AUTOSCORER_AUTO_MIN_CAMERAS", "0", "at least 1"),
            ("AUTOSCORER_CAMERA_FOURCC", "MJP", "four characters"),
            ("AUTOSCORER_CAMERA_FPS", "-1", "positive"),
        ):
            with self.subTest(name=name):
                with patch.dict("os.environ", {name: value}):
                    with self.assertRaisesRegex(ValueError, message):
                        Settings.from_environment()


if __name__ == "__main__":
    unittest.main()
