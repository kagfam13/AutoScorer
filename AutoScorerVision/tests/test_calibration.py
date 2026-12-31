import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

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

    def test_four_points_fit_exactly_so_no_residual_is_reported(self) -> None:
        self.calibrate()

        self.assertIsNone(self.store.get(1).rms_error_mm)

    def test_extra_landmarks_report_the_fit_residual_in_millimetres(self) -> None:
        self.store.calibrate(
            camera_id=1,
            image_width=640,
            image_height=480,
            image_points=[(0, 0), (639, 0), (639, 479), (0, 479), (320, 240)],
            board_points=[(-100, 100), (100, 100), (100, -100), (-100, -100), (6, -4)],
        )

        residual = self.store.get(1).rms_error_mm

        self.assertIsNotNone(residual)
        self.assertGreater(residual, 0.5)
        self.assertLess(residual, 10)

    def test_fingerprint_is_persisted_and_can_be_attached_later(self) -> None:
        self.calibrate()
        fingerprint = np.arange(36 * 64, dtype=np.uint8).reshape(36, 64)

        self.store.set_fingerprint(1, fingerprint)
        reloaded = CalibrationStore(self.path)

        np.testing.assert_array_equal(reloaded.get(1).fingerprint, fingerprint)
        np.testing.assert_array_equal(reloaded.fingerprints()[1], fingerprint)
        with self.assertRaisesRegex(ValueError, "not calibrated"):
            reloaded.set_fingerprint(9, fingerprint)

    def test_loads_version_one_files_written_before_fingerprints(self) -> None:
        self.path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "cameras": {
                        "2": {
                            "imageWidth": 640,
                            "imageHeight": 480,
                            "homography": np.eye(3).tolist(),
                            "pointCount": 4,
                        }
                    },
                }
            ),
            encoding="utf-8",
        )

        calibration = CalibrationStore(self.path).get(2)

        self.assertIsNotNone(calibration)
        self.assertIsNone(calibration.fingerprint)
        self.assertEqual(CalibrationStore(self.path).fingerprints(), {2: None})

    def test_rejects_unknown_file_versions(self) -> None:
        self.path.write_text(json.dumps({"version": 99, "cameras": {}}), encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "version"):
            CalibrationStore(self.path)


if __name__ == "__main__":
    unittest.main()
