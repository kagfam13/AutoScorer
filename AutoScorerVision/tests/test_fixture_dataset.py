import json
from pathlib import Path
import tempfile
import unittest

import cv2
import numpy as np

from autoscorervision.fixture_dataset import inspect_fixture_dataset


class FixtureDatasetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def write_fixture(self, missing_after_image: bool = False) -> None:
        fixture_dir = self.root / "sample"
        fixture_dir.mkdir()
        for path in (
            "empty/camera-1.jpg",
            "dart-01/before/camera-1.jpg",
        ):
            image = fixture_dir / path
            image.parent.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(image), np.zeros((8, 8, 3), dtype=np.uint8))
        after_path = "dart-01/after/camera-1.jpg"
        if not missing_after_image:
            image = fixture_dir / after_path
            image.parent.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(image), np.zeros((8, 8, 3), dtype=np.uint8))

        manifest = {
            "formatVersion": 2,
            "emptyBoardImages": {"1": "empty/camera-1.jpg"},
            "cameras": [{"cameraId": 1}],
            "negativeTransitions": [
                {
                    "sampleIndex": 1,
                    "label": "no_new_dart",
                    "views": [
                        {
                            "cameraId": 1,
                            "beforeImage": "dart-01/before/camera-1.jpg",
                            "afterImage": after_path,
                        }
                    ],
                }
            ],
            "darts": [
                {
                    "targetBoardMm": {"x": -10.0, "y": 25.0},
                    "labeledCameraId": 1,
                    "views": [
                        {
                            "cameraId": 1,
                            "beforeImage": "dart-01/before/camera-1.jpg",
                            "afterImage": after_path,
                            "tipVisible": True,
                        }
                    ],
                }
            ],
        }
        (fixture_dir / "manifest.json").write_text(
            json.dumps(manifest),
            encoding="utf-8",
        )

    def test_summarizes_complete_recorded_fixture(self) -> None:
        self.write_fixture()

        report = inspect_fixture_dataset(self.root)

        self.assertEqual(report.fixture_count, 1)
        self.assertEqual(report.dart_count, 1)
        self.assertEqual(report.camera_views, {1: 1})
        self.assertEqual(report.visible_camera_views, {1: 1})
        self.assertEqual(report.unreviewed_camera_views, {})
        self.assertEqual(report.negative_transition_count, 1)
        self.assertEqual(report.negative_camera_views, {1: 1})
        self.assertEqual(report.issues, [])

    def test_reports_missing_images(self) -> None:
        self.write_fixture(missing_after_image=True)

        report = inspect_fixture_dataset(self.root)

        self.assertEqual(report.camera_views, {})
        self.assertTrue(any("missing image dart-01/after/camera-1.jpg" in issue for issue in report.issues))

    def test_reports_unreadable_images(self) -> None:
        self.write_fixture()
        (self.root / "sample" / "dart-01" / "after" / "camera-1.jpg").write_bytes(b"not an image")

        report = inspect_fixture_dataset(self.root)

        self.assertTrue(any("unreadable image dart-01/after/camera-1.jpg" in issue for issue in report.issues))

    def test_accepts_manual_board_coordinate_labels(self) -> None:
        self.write_fixture()
        manifest_path = self.root / "sample" / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["darts"][0]["labelSource"] = "manual_board"
        del manifest["darts"][0]["labeledCameraId"]
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        report = inspect_fixture_dataset(self.root)

        self.assertEqual(report.issues, [])

    def test_counts_manual_board_views_without_visibility_review(self) -> None:
        self.write_fixture()
        manifest_path = self.root / "sample" / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        dart = manifest["darts"][0]
        dart["labelSource"] = "manual_board"
        del dart["labeledCameraId"]
        del dart["views"][0]["tipVisible"]
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        report = inspect_fixture_dataset(self.root)

        self.assertEqual(report.visible_camera_views, {})
        self.assertEqual(report.unreviewed_camera_views, {1: 1})


if __name__ == "__main__":
    unittest.main()
