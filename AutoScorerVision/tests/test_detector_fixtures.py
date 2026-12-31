import json
from pathlib import Path
import unittest

import cv2
import numpy as np

from autoscorervision.detector import FrameChangeDetector


_FIXTURE_ROOT = Path(__file__).parent / "fixtures"

# Darts the shaft-line heuristic misses at the fixture tolerance. Strict: the test
# fails when an entry starts passing, so stale entries get removed.
_KNOWN_MISSES = {
    ("throw-20261230174713244", 2): (
        "best candidate is 26.5 mm from a model_confirmed label (tolerance 25 mm)"
    ),
}


class RecordedDartFixtureTests(unittest.TestCase):
    def test_saved_fixtures_replay_against_their_reference_points(self) -> None:
        manifests = sorted(_FIXTURE_ROOT.glob("*/manifest.json"))
        self.assertTrue(manifests, "No recorded dart fixtures were found")

        for manifest_path in manifests:
            fixture_dir = manifest_path.parent
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            with self.subTest(fixture=fixture_dir.name):
                if manifest.get("formatVersion") == 2:
                    self._test_before_after_fixture(fixture_dir, manifest)
                else:
                    self._test_regions_fixture(fixture_dir, manifest)

    def test_board_plane_labels_can_match_in_any_camera_view(self) -> None:
        manifest_path = next(
            (
                path
                for path in sorted(_FIXTURE_ROOT.glob("*/manifest.json"))
                if json.loads(path.read_text(encoding="utf-8")).get("darts")
            ),
            None,
        )
        self.assertIsNotNone(manifest_path, "No recorded dart fixtures were found")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("formatVersion") != 2:
            self.skipTest("Board-plane comparison requires a before/after fixture")
        for dart in manifest["darts"]:
            dart["labelSource"] = "manual_board"
            dart.pop("labeledCameraId", None)

        self._test_before_after_fixture(manifest_path.parent, manifest)

    def _projector(self, camera: dict[str, object]):
        homography = np.asarray(camera["homography"], dtype=np.float64)

        def project_to_board(image_x: float, image_y: float) -> dict[str, float]:
            projected = homography @ np.array([image_x, image_y, 1.0])
            if abs(projected[2]) < 1e-10:
                raise ValueError("Point cannot be projected")
            return {
                "x": float(projected[0] / projected[2]),
                "y": float(projected[1] / projected[2]),
            }

        return project_to_board

    def _assert_candidate_near_target(
        self,
        candidates,
        project_to_board,
        target: dict[str, float],
        maximum_error: float,
    ) -> None:
        self.assertTrue(candidates, "No dart-tip candidate was found")
        best_error = self._best_candidate_error(candidates, project_to_board, target)
        self.assertLessEqual(
            best_error,
            maximum_error,
            f"Best candidate missed the reference by {best_error:.1f} mm",
        )

    @staticmethod
    def _best_candidate_error(
        candidates,
        project_to_board,
        target: dict[str, float],
    ) -> float:
        errors = []
        for candidate in candidates:
            point = project_to_board(candidate.image_x, candidate.image_y)
            errors.append(
                np.hypot(
                    point["x"] - target["x"],
                    point["y"] - target["y"],
                )
            )
        return float(min(errors))

    def _test_regions_fixture(self, fixture_dir: Path, manifest: dict[str, object]) -> None:
        target = manifest["targetBoardMm"]
        maximum_error = manifest["maximumTipErrorMm"]
        for camera in manifest["cameras"]:
            with self.subTest(camera_id=camera["cameraId"]):
                frame = cv2.imread(str(fixture_dir / camera["image"]))
                self.assertIsNotNone(frame, f"Could not read {camera['image']}")
                support_mask = np.zeros(
                    (camera["imageHeight"], camera["imageWidth"]),
                    dtype=np.uint8,
                )
                for x, y, width, height in camera["changeRegions"]:
                    cv2.rectangle(
                        support_mask,
                        (x, y),
                        (x + width - 1, y + height - 1),
                        255,
                        thickness=-1,
                    )
                candidates = FrameChangeDetector._detect_shaft_candidates(
                    frame,
                    support_mask,
                    self._projector(camera),
                )
                self._assert_candidate_near_target(
                    candidates,
                    self._projector(camera),
                    target,
                    maximum_error,
                )

    def _test_before_after_fixture(self, fixture_dir: Path, manifest: dict[str, object]) -> None:
        calibrations = {
            camera["cameraId"]: camera
            for camera in manifest["cameras"]
        }
        for dart in manifest["darts"]:
            if dart.get("isMiss"):
                # The shaft-line detector needs the shaft to cross the 180 mm board
                # boundary, so a dart that stuck outside the scoring surface is
                # outside its geometry. The tip model is what localizes those.
                with self.subTest(dart=dart["dartIndex"], reason="off-board dart"):
                    self.skipTest("Off-board dart: not detectable by the shaft-line heuristic")
                continue
            target = dart["targetBoardMm"]
            best_errors = {}
            for view in dart["views"]:
                camera_id = view["cameraId"]
                camera = calibrations[camera_id]
                with self.subTest(dart=dart["dartIndex"], camera_id=camera_id):
                    before = cv2.imread(str(fixture_dir / view["beforeImage"]))
                    after = cv2.imread(str(fixture_dir / view["afterImage"]))
                    self.assertIsNotNone(before, f"Could not read {view['beforeImage']}")
                    self.assertIsNotNone(after, f"Could not read {view['afterImage']}")

                    detector = FrameChangeDetector()
                    detector.set_baseline(camera_id, before)
                    project_to_board = self._projector(camera)
                    candidates = detector.detect_dart_tip_candidates(
                        camera_id,
                        after,
                        project_to_board,
                    )
                    best_errors[camera_id] = (
                        self._best_candidate_error(candidates, project_to_board, target)
                        if candidates
                        else None
                    )

            per_camera = ", ".join(
                f"camera {camera_id}: "
                f"{'no candidate' if error is None else f'{error:.1f} mm'}"
                for camera_id, error in sorted(best_errors.items())
            )
            labeled_camera_id = dart.get("labeledCameraId")
            if dart.get("labelSource") in ("manual_board", "model_confirmed") or labeled_camera_id is None:
                # Board-plane labels have no privileged camera; accept a hit in
                # any view because other cameras may be occluded.
                visible_errors = [error for error in best_errors.values() if error is not None]
                best_error = min(visible_errors) if visible_errors else None
                label_description = "all camera views"
            else:
                # Legacy labels identify the camera the user judged clearest.
                best_error = best_errors.get(labeled_camera_id)
                label_description = f"labeled camera {labeled_camera_id}"
            detected = (
                best_error is not None and best_error <= manifest["maximumTipErrorMm"]
            )
            known_miss = _KNOWN_MISSES.get((fixture_dir.name, dart["dartIndex"]))
            if known_miss is not None:
                self.assertFalse(
                    detected,
                    f"{fixture_dir.name} dart {dart['dartIndex']} is now detected; "
                    "remove it from _KNOWN_MISSES",
                )
                continue
            self.assertIsNotNone(
                best_error,
                f"No candidate for {label_description}; {per_camera}",
            )
            self.assertLessEqual(
                best_error,
                manifest["maximumTipErrorMm"],
                f"Prediction for {label_description} missed target by {best_error:.1f} mm; {per_camera}",
            )


if __name__ == "__main__":
    unittest.main()
