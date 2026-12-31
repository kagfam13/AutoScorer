import unittest

from autoscorervision.fusion import fuse_board_predictions, select_consistent_candidates


def _candidate(camera_id: int, x: float, y: float) -> dict[str, object]:
    return {
        "cameraId": camera_id,
        "status": "candidate",
        "boardMm": {"x": x, "y": y},
    }


class CameraPredictionFusionTests(unittest.TestCase):
    def test_fuses_agreeing_cameras_and_flags_outlier(self) -> None:
        result = fuse_board_predictions(
            [
                _candidate(1, 10.0, 20.0),
                _candidate(2, 11.0, 19.0),
                _candidate(3, 100.0, 110.0),
            ]
        )

        self.assertEqual(result["status"], "outlier_review")
        self.assertEqual(result["boardMm"], {"x": 10.5, "y": 19.5})
        self.assertEqual(result["cameraIds"], [1, 2])
        self.assertEqual(result["outlierCameraIds"], [3])
        self.assertTrue(result["reviewRequired"])

    def test_requires_manual_review_when_camera_estimates_disagree(self) -> None:
        result = fuse_board_predictions(
            [_candidate(1, 0.0, 0.0), _candidate(2, 100.0, 100.0)]
        )

        self.assertEqual(result["status"], "disagreement")
        self.assertIsNone(result["boardMm"])
        self.assertEqual(result["outlierCameraIds"], [1, 2])
        self.assertTrue(result["reviewRequired"])

    def test_does_not_choose_between_equal_sized_agreement_groups(self) -> None:
        result = fuse_board_predictions(
            [
                _candidate(1, 0.0, 0.0),
                _candidate(2, 20.0, 0.0),
                _candidate(3, 40.0, 0.0),
            ]
        )

        self.assertEqual(result["status"], "disagreement")
        self.assertIsNone(result["boardMm"])

    def test_single_or_uncalibrated_view_is_not_reported_as_fused(self) -> None:
        single = fuse_board_predictions([_candidate(1, 20.0, 30.0)])
        uncalibrated = fuse_board_predictions(
            [
                {
                    "cameraId": 2,
                    "status": "candidate_uncalibrated",
                    "boardMm": None,
                }
            ]
        )

        self.assertEqual(single["status"], "single_view")
        self.assertIsNone(single["boardMm"])
        self.assertEqual(uncalibrated["status"], "no_candidates")

    def test_rejects_duplicate_camera_and_invalid_tolerance(self) -> None:
        with self.assertRaisesRegex(ValueError, "one board prediction per camera"):
            fuse_board_predictions([_candidate(1, 0.0, 0.0), _candidate(1, 1.0, 1.0)])
        with self.assertRaisesRegex(ValueError, "positive finite distance"):
            fuse_board_predictions([], tolerance_mm=0.0)


def _point(x: float, y: float) -> dict[str, float]:
    return {"x": x, "y": y}


class SelectConsistentCandidatesTests(unittest.TestCase):
    def test_agreeing_top_candidates_are_kept(self) -> None:
        chosen = select_consistent_candidates(
            {
                1: [_point(10, 20), _point(200, 0)],
                2: [_point(11, 19)],
                3: [_point(9, 21), _point(-100, 40)],
            }
        )

        self.assertEqual(chosen, {1: 0, 2: 0, 3: 0})

    def test_a_lower_ranked_candidate_is_used_when_the_top_one_is_spurious(self) -> None:
        chosen = select_consistent_candidates(
            {
                1: [_point(-140, 90), _point(10, 20)],
                2: [_point(11, 19)],
            }
        )

        self.assertEqual(chosen, {1: 1, 2: 0})

    def test_the_larger_set_of_cameras_wins(self) -> None:
        chosen = select_consistent_candidates(
            {
                1: [_point(0, 0), _point(50, 50)],
                2: [_point(2, 2), _point(52, 52)],
                3: [_point(51, 49)],
            }
        )

        self.assertEqual(chosen, {1: 1, 2: 1, 3: 0})

    def test_better_ranked_candidates_beat_a_slightly_tighter_spread(self) -> None:
        chosen = select_consistent_candidates(
            {
                1: [_point(0, 0), _point(20, 0)],
                2: [_point(10, 0), _point(20, 1)],
            }
        )

        self.assertEqual(chosen, {1: 0, 2: 0})

    def test_nothing_is_chosen_without_agreement_or_with_one_camera(self) -> None:
        self.assertEqual(
            select_consistent_candidates({1: [_point(0, 0)], 2: [_point(100, 100)]}), {}
        )
        self.assertEqual(select_consistent_candidates({1: [_point(0, 0)]}), {})
        self.assertEqual(select_consistent_candidates({1: [], 2: []}), {})

    def test_the_tolerance_is_respected_and_validated(self) -> None:
        candidates = {1: [_point(0, 0)], 2: [_point(20, 0)]}

        self.assertEqual(select_consistent_candidates(candidates, 25.0), {1: 0, 2: 0})
        self.assertEqual(select_consistent_candidates(candidates, 10.0), {})
        with self.assertRaisesRegex(ValueError, "positive finite distance"):
            select_consistent_candidates(candidates, float("nan"))


if __name__ == "__main__":
    unittest.main()
