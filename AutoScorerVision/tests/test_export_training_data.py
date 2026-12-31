import json
from pathlib import Path
import tempfile
import unittest

import cv2
import numpy as np

from autoscorervision.export_training_data import export_training_data


class TrainingDataExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.temp_root = Path(self.temp_dir.name)
        self.fixture_root = self.temp_root / "fixtures"
        self.fixture_root.mkdir()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def write_fixture(
        self,
        name: str,
        *,
        visibility: bool | None,
        legacy_camera_label: bool = False,
        negative: bool = False,
    ) -> None:
        fixture_dir = self.fixture_root / name
        image_paths = [
            "empty/camera-1.jpg",
            "dart-01/before/camera-1.jpg",
            "dart-01/after/camera-1.jpg",
        ]
        if negative:
            image_paths.extend(
                [
                    "negative-01/before/camera-1.jpg",
                    "negative-01/after/camera-1.jpg",
                ]
            )
        for relative_path in image_paths:
            image_path = fixture_dir / relative_path
            image_path.parent.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(image_path), np.zeros((8, 8, 3), dtype=np.uint8))

        view = {
            "cameraId": 1,
            "beforeImage": "dart-01/before/camera-1.jpg",
            "afterImage": "dart-01/after/camera-1.jpg",
        }
        dart = {
            "dartIndex": 1,
            "targetBoardMm": {"x": 2.0, "y": 3.0},
            "labelSource": "manual_board",
            "views": [view],
        }
        if visibility is not None:
            view["tipVisible"] = visibility
        if legacy_camera_label:
            dart["labelSource"] = "camera_projection"
            dart["labeledCameraId"] = 1
            dart["labeledImagePoint"] = {"x": 1.5, "y": 2.5}

        negatives = []
        if negative:
            negatives.append(
                {
                    "sampleIndex": 1,
                    "label": "no_new_dart",
                    "views": [
                        {
                            "cameraId": 1,
                            "beforeImage": "negative-01/before/camera-1.jpg",
                            "afterImage": "negative-01/after/camera-1.jpg",
                            "changeRegions": [],
                        }
                    ],
                }
            )

        manifest = {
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
            "darts": [dart],
            "negativeTransitions": negatives,
        }
        (fixture_dir / "manifest.json").write_text(
            json.dumps(manifest),
            encoding="utf-8",
        )

    def test_exports_visible_labels_and_negatives_with_session_splits(self) -> None:
        self.write_fixture("visible", visibility=True)
        visible_manifest_path = self.fixture_root / "visible" / "manifest.json"
        visible_manifest = json.loads(
            visible_manifest_path.read_text(encoding="utf-8")
        )
        visible_manifest["darts"][0]["views"][0].update(
            {
                "flightVisible": True,
                "flightImagePointPx": {"x": 7.0, "y": 7.0},
                "flightImageRegionPx": {
                    "x": 6.0,
                    "y": 6.0,
                    "width": 2.0,
                    "height": 2.0,
                },
            }
        )
        visible_manifest_path.write_text(
            json.dumps(visible_manifest),
            encoding="utf-8",
        )
        self.write_fixture("occluded", visibility=False)
        self.write_fixture("unreviewed", visibility=None, negative=True)
        self.write_fixture(
            "legacy",
            visibility=None,
            legacy_camera_label=True,
        )
        output = self.temp_root / "export"

        summary = export_training_data(self.fixture_root, output, seed=7)

        self.assertEqual(summary["positiveViewCount"], 2)
        self.assertEqual(summary["flightNegativeViewCount"], 1)
        self.assertEqual(summary["negativeViewCount"], 1)
        self.assertEqual(summary["skippedOccludedViews"], 1)
        self.assertEqual(summary["skippedUnreviewedViews"], 1)
        split_data = json.loads((output / "splits.json").read_text(encoding="utf-8"))
        sessions = split_data["sessions"]
        self.assertEqual(set(sessions), {"train", "validation", "test"})
        assigned = [name for names in sessions.values() for name in names]
        self.assertEqual(len(assigned), len(set(assigned)))

        rows = []
        for split in ("train", "validation", "test"):
            path = output / f"{split}.jsonl"
            rows.extend(
                json.loads(line)
                for line in path.read_text(encoding="utf-8").splitlines()
            )
        board_label = next(row for row in rows if row["fixture"] == "visible")
        self.assertEqual(board_label["targetImagePointPx"], {"x": 2.0, "y": 3.0})
        self.assertEqual(
            board_label["flightImagePointPx"],
            {"x": 7.0, "y": 7.0},
        )
        self.assertEqual(
            board_label["flightImageRegionPx"],
            {
                "x": 6.0,
                "y": 6.0,
                "width": 2.0,
                "height": 2.0,
            },
        )
        legacy_label = next(row for row in rows if row["fixture"] == "legacy")
        self.assertEqual(legacy_label["targetImagePointPx"], {"x": 1.5, "y": 2.5})
        negative = next(row for row in rows if row["label"] == "no_new_dart")
        self.assertIsNone(negative["targetImagePointPx"])

    def test_exports_missed_dart_tip_with_miss_metadata(self) -> None:
        self.write_fixture("miss", visibility=True)
        manifest_path = self.fixture_root / "miss" / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["darts"][0]["targetBoardMm"] = {"x": 0, "y": 175}
        manifest["darts"][0]["isMiss"] = True
        manifest["cameras"][0]["homography"] = [
            [100, 0, 0],
            [0, 100, 0],
            [0, 0, 1],
        ]
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        output = self.temp_root / "miss-export"
        summary = export_training_data(self.fixture_root, output)
        rows = [
            json.loads(line)
            for line in (output / "train.jsonl").read_text(encoding="utf-8").splitlines()
        ]

        self.assertEqual(summary["missDartCount"], 1)
        self.assertEqual(summary["missViewCount"], 1)
        self.assertEqual(rows[0]["label"], "dart_tip")
        self.assertTrue(rows[0]["isMiss"])
        self.assertEqual(rows[0]["targetBoardMm"], {"x": 0, "y": 175})

    def test_exports_confirmed_model_position_as_reviewed_training_label(self) -> None:
        self.write_fixture("confirmed", visibility=True)
        manifest_path = self.fixture_root / "confirmed" / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["darts"][0]["labelSource"] = "model_confirmed"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        output = self.temp_root / "confirmed-export"
        export_training_data(self.fixture_root, output)
        row = json.loads(
            (output / "train.jsonl").read_text(encoding="utf-8").splitlines()[0]
        )

        self.assertEqual(row["labelSource"], "model_confirmed")
        self.assertEqual(row["targetSource"], "confirmed_model_board_estimate")


if __name__ == "__main__":
    unittest.main()
