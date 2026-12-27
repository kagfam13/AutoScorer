import json
from pathlib import Path
import tempfile
import unittest

import cv2
import numpy as np

from autoscorervision.review_fixture_visibility import (
    pending_visibility_views,
    save_visibility,
)


class FixtureVisibilityReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.fixture_root = Path(self.temp_dir.name) / "fixtures"
        fixture_dir = self.fixture_root / "session-a"
        for relative_path in (
            "empty/camera-1.jpg",
            "dart-01/before/camera-1.jpg",
            "dart-01/after/camera-1.jpg",
        ):
            image_path = fixture_dir / relative_path
            image_path.parent.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(image_path), np.zeros((8, 8, 3), dtype=np.uint8))

        self.manifest_path = fixture_dir / "manifest.json"
        self.manifest = {
            "formatVersion": 2,
            "emptyBoardImages": {"1": "empty/camera-1.jpg"},
            "cameras": [
                {
                    "cameraId": 1,
                    "imageWidth": 8,
                    "imageHeight": 8,
                    "homography": np.eye(3).tolist(),
                }
            ],
            "darts": [
                {
                    "dartIndex": 1,
                    "labelSource": "manual_board",
                    "targetBoardMm": {"x": 2.0, "y": 3.0},
                    "views": [
                        {
                            "cameraId": 1,
                            "beforeImage": "dart-01/before/camera-1.jpg",
                            "afterImage": "dart-01/after/camera-1.jpg",
                        }
                    ],
                }
            ],
            "negativeTransitions": [],
        }
        self.manifest_path.write_text(json.dumps(self.manifest), encoding="utf-8")
        label_path = fixture_dir / "dart-01" / "label.json"
        label_path.parent.mkdir(parents=True, exist_ok=True)
        label_path.write_text(
            json.dumps(self.manifest["darts"][0]),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_saves_visibility_to_manifest_and_dart_label(self) -> None:
        pending = pending_visibility_views(self.fixture_root)
        self.assertEqual(len(pending), 1)
        item = pending[0]

        save_visibility(
            item["manifestPath"],
            item["dartIndex"],
            item["cameraId"],
            tip_visible=True,
        )

        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        label_path = self.manifest_path.parent / "dart-01" / "label.json"
        label = json.loads(label_path.read_text(encoding="utf-8"))
        self.assertIs(manifest["darts"][0]["views"][0]["tipVisible"], True)
        self.assertIs(label["views"][0]["tipVisible"], True)
        self.assertEqual(pending_visibility_views(self.fixture_root), [])


if __name__ == "__main__":
    unittest.main()
