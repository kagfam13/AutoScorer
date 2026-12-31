from pathlib import Path
import tempfile
import unittest

import cv2
import numpy as np

from autoscorervision.tip_model import _feature_at, _hog_descriptor, difference_image
from autoscorervision.train_tip_model import (
    _build_training_data,
    _flight_region_centers,
)


class TipModelTrainingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        before_path = self.root / "before.jpg"
        after_path = self.root / "after.jpg"
        before = np.zeros((160, 160, 3), dtype=np.uint8)
        after = before.copy()
        cv2.line(after, (12, 20), (42, 20), (255, 255, 255), 5)
        cv2.ellipse(after, (120, 120), (14, 10), 0, 0, 360, (255, 255, 255), -1)
        self.assertTrue(cv2.imwrite(str(before_path), before))
        self.assertTrue(cv2.imwrite(str(after_path), after))
        self.row = {
            "sampleId": "sample:dart-01:camera-1",
            "label": "dart_tip",
            "beforeImage": before_path.name,
            "afterImage": after_path.name,
            "targetImagePointPx": {"x": 20, "y": 20},
            "flightImagePointPx": {"x": 120, "y": 120},
        }

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_flight_annotation_adds_explicit_negative_training_patch(self) -> None:
        features, labels, counts = _build_training_data(
            [self.row],
            self.root,
            seed=42,
        )

        self.assertEqual(counts["dart_tip"], 5)
        self.assertEqual(counts["flight_hard_negative"], 1)
        self.assertEqual(labels[-1], -1)
        before = cv2.imread(str(self.root / "before.jpg"))
        after = cv2.imread(str(self.root / "after.jpg"))
        expected = _feature_at(
            _hog_descriptor(),
            difference_image(before, after),
            120,
            120,
        )
        np.testing.assert_array_equal(features[-1], expected)

    def test_rejects_flight_annotation_overlapping_tip_patch(self) -> None:
        self.row["flightImagePointPx"] = {"x": 60, "y": 20}

        with self.assertRaisesRegex(ValueError, "too close to the tip"):
            _build_training_data([self.row], self.root, seed=42)

    def test_samples_multiple_hard_negatives_across_flight_region(self) -> None:
        self.row["flightImageRegionPx"] = {
            "x": 100,
            "y": 100,
            "width": 40,
            "height": 40,
        }

        features, labels, counts = _build_training_data(
            [self.row],
            self.root,
            seed=42,
        )

        self.assertEqual(counts["flight_hard_negative"], 5)
        np.testing.assert_array_equal(labels[-5:], np.full(5, -1, dtype=np.int32))
        self.assertEqual(features.shape[0], labels.shape[0])

    def test_flight_negative_centers_cover_different_changed_pixels(self) -> None:
        after = cv2.imread(str(self.root / "after.jpg"))
        before = cv2.imread(str(self.root / "before.jpg"))
        centers = _flight_region_centers(
            difference_image(before, after),
            (20, 20),
            {"x": 100, "y": 100, "width": 40, "height": 40},
            "sample:dart-01:camera-1",
        )

        self.assertEqual(len(centers), 5)
        self.assertGreaterEqual(
            max(x for x, _ in centers) - min(x for x, _ in centers),
            10,
        )
        self.assertGreaterEqual(
            max(y for _, y in centers) - min(y for _, y in centers),
            10,
        )

    def test_rejects_flight_region_without_changed_pixels(self) -> None:
        self.row["flightImageRegionPx"] = {
            "x": 70,
            "y": 70,
            "width": 20,
            "height": 20,
        }

        with self.assertRaisesRegex(ValueError, "no changed pixels"):
            _build_training_data([self.row], self.root, seed=42)


if __name__ == "__main__":
    unittest.main()
