import tempfile
import unittest
from pathlib import Path

from autoscorervision.calibration import CalibrationStore


class CalibrationStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name) / "calibrations.json"
        self.store = CalibrationStore(self.path)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def calibrate(self) -> None:
        self.store.calibrate(
            camera_id=1,
            image_width=640,
            image_height=480,
            image_points=[(0, 0), (639, 0), (639, 479), (0, 479)],
            board_points=[(-100, 100), (100, 100), (100, -100), (-100, -100)],
        )

    def test_maps_image_center_to_board_center(self) -> None:
        self.calibrate()

        projected = self.store.get(1).project(319.5, 239.5)

        self.assertAlmostEqual(projected["x"], 0, places=5)
        self.assertAlmostEqual(projected["y"], 0, places=5)

    def test_persists_calibration_across_store_instances(self) -> None:
        self.calibrate()

        reloaded = CalibrationStore(self.path).get(1)

        self.assertIsNotNone(reloaded)
        self.assertEqual(reloaded.point_count, 4)
        self.assertAlmostEqual(reloaded.project(319.5, 239.5)["x"], 0, places=5)

    def test_rejects_collinear_points(self) -> None:
        with self.assertRaisesRegex(ValueError, "collinear"):
            self.store.calibrate(
                camera_id=1,
                image_width=640,
                image_height=480,
                image_points=[(10, 10), (20, 20), (30, 30), (40, 40)],
                board_points=[(-100, 100), (100, 100), (100, -100), (-100, -100)],
            )

    def test_rejects_projection_outside_calibrated_image(self) -> None:
        self.calibrate()
        calibration = self.store.get(1)

        with self.assertRaisesRegex(ValueError, "outside"):
            calibration.project(640, 240)

    def test_rejects_different_projection_image_dimensions(self) -> None:
        self.calibrate()
        calibration = self.store.get(1)

        with self.assertRaisesRegex(ValueError, "dimensions"):
            calibration.project(320, 240, image_width=1280, image_height=720)


if __name__ == "__main__":
    unittest.main()
