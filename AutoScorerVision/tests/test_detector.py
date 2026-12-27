import unittest
from unittest.mock import patch

import cv2
import numpy as np

from autoscorervision.detector import FrameChangeDetector


class FrameChangeDetectorTests(unittest.TestCase):
    def test_baseline_can_be_read_without_exposing_mutable_state(self) -> None:
        detector = FrameChangeDetector()
        baseline = np.zeros((10, 10), dtype=np.uint8)
        detector.set_baseline(1, baseline)

        result = detector.get_baseline(1)
        self.assertIsNotNone(result)
        result[0, 0] = 255

        np.testing.assert_array_equal(detector.get_baseline(1), baseline)
        self.assertIsNone(detector.get_baseline(2))

    def test_finds_changed_region_against_baseline(self) -> None:
        detector = FrameChangeDetector(minimum_area=10)
        baseline = np.zeros((100, 100), dtype=np.uint8)
        current = baseline.copy()
        current[30:60, 40:50] = 255
        detector.set_baseline(0, baseline)

        regions = detector.detect(0, current)

        self.assertEqual(len(regions), 1)
        self.assertGreaterEqual(regions[0].area, 10)
        self.assertLessEqual(regions[0].x, 40)
        self.assertGreaterEqual(regions[0].x + regions[0].width, 49)

    def test_batch_baseline_update_is_atomic(self) -> None:
        detector = FrameChangeDetector(minimum_area=10)
        original = np.zeros((100, 100), dtype=np.uint8)
        detector.set_baseline(1, original)

        with self.assertRaises(ValueError):
            detector.set_baselines(
                {
                    1: np.full((100, 100), 255, dtype=np.uint8),
                    2: np.zeros((100, 100, 1), dtype=np.uint8),
                }
            )

        self.assertEqual(detector.detect(1, original), [])
        self.assertFalse(detector.has_baseline(2))

    def test_requires_baseline(self) -> None:
        detector = FrameChangeDetector()

        with self.assertRaisesRegex(ValueError, "No baseline"):
            detector.detect(0, np.zeros((10, 10), dtype=np.uint8))

    def test_tip_candidates_require_baseline(self) -> None:
        detector = FrameChangeDetector()

        with self.assertRaisesRegex(ValueError, "No baseline"):
            detector.detect_dart_tip_candidates(0, np.zeros((10, 10), dtype=np.uint8))

    def test_rejects_different_frame_dimensions(self) -> None:
        detector = FrameChangeDetector()
        detector.set_baseline(0, np.zeros((10, 10), dtype=np.uint8))

        with self.assertRaisesRegex(ValueError, "dimensions"):
            detector.detect(0, np.zeros((11, 10), dtype=np.uint8))

    def test_finds_narrow_end_of_tapered_changed_shape(self) -> None:
        detector = FrameChangeDetector()
        baseline = np.full((180, 200), 180, dtype=np.uint8)
        current = baseline.copy()
        dart_shape = np.array(
            [[35, 80], [112, 99], [136, 89], [127, 102], [139, 116], [111, 106]],
            dtype=np.int32,
        )
        cv2.fillPoly(current, [dart_shape], 20)
        detector.set_baseline(1, baseline)

        candidates = detector.detect_dart_tip_candidates(1, current)

        self.assertEqual(len(candidates), 1)
        self.assertLess(abs(candidates[0].image_x - 35), 8)
        self.assertLess(abs(candidates[0].image_y - 80), 8)
        self.assertGreater(candidates[0].shape_score, 0.5)

    def test_reports_low_shape_score_contour_for_manual_review(self) -> None:
        detector = FrameChangeDetector()
        baseline = np.full((180, 200), 180, dtype=np.uint8)
        current = baseline.copy()
        dart_shape = np.array(
            [[35, 80], [112, 99], [136, 89], [127, 102], [139, 116], [111, 106]],
            dtype=np.int32,
        )
        cv2.fillPoly(current, [dart_shape], 20)
        detector.set_baseline(1, baseline)

        with patch.object(FrameChangeDetector, "_tip_shape_score", return_value=0.29):
            candidates = detector.detect_dart_tip_candidates(1, current)

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].shape_score, 0.29)

    def test_locates_changed_shaft_line_crossing_board_boundary(self) -> None:
        detector = FrameChangeDetector()
        baseline = np.zeros((240, 240), dtype=np.uint8)
        current = baseline.copy()
        cv2.line(current, (120, 70), (120, 0), 255, 7)
        detector.set_baseline(1, baseline)

        candidates = detector.detect_dart_tip_candidates(
            1,
            current,
            project_to_board=lambda x, y: {
                "x": (x - 120) * 2,
                "y": (120 - y) * 2,
            },
        )

        self.assertTrue(candidates)
        self.assertEqual(candidates[0].method, "shaft-line")
        self.assertLess(abs(candidates[0].image_x - 120), 3)
        self.assertLess(abs(candidates[0].image_y - 70), 4)

    def test_rejects_tapered_changed_shape_clipped_at_frame_edge(self) -> None:
        detector = FrameChangeDetector()
        baseline = np.full((180, 200), 180, dtype=np.uint8)
        current = baseline.copy()
        dart_shape = np.array(
            [[35, 145], [112, 164], [136, 154], [127, 167], [139, 190], [111, 171]],
            dtype=np.int32,
        )
        cv2.fillPoly(current, [dart_shape], 20)
        detector.set_baseline(1, baseline)

        candidates = detector.detect_dart_tip_candidates(1, current)

        self.assertEqual(candidates, [])


if __name__ == "__main__":
    unittest.main()

