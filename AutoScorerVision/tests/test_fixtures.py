import json
from pathlib import Path
import tempfile
import unittest

import cv2
import numpy as np

from autoscorervision.fixtures import FixtureRecorder


class FakeCalibration:
    image_width = 80
    image_height = 80
    homography = np.eye(3)

    def project(
        self,
        image_x: float,
        image_y: float,
        image_width: int | None = None,
        image_height: int | None = None,
    ) -> dict[str, float]:
        if image_width != self.image_width or image_height != self.image_height:
            raise ValueError("Image dimensions differ from calibration")
        if not 0 <= image_x < self.image_width or not 0 <= image_y < self.image_height:
            raise ValueError("Image point is outside calibration")
        return {"x": image_x, "y": image_y}


class FixtureRecorderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.fixture_root = Path(self.temp_dir.name) / "fixtures"
        self.recorder = FixtureRecorder(self.fixture_root)
        self.camera_ids = (1, 2, 3)
        self.calibrations = {
            camera_id: FakeCalibration()
            for camera_id in self.camera_ids
        }
        self.empty_frames = {
            camera_id: np.zeros((80, 80, 3), dtype=np.uint8)
            for camera_id in self.camera_ids
        }

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    @staticmethod
    def _frame_with_darts(count: int) -> dict[int, np.ndarray]:
        frames = {
            camera_id: np.zeros((80, 80, 3), dtype=np.uint8)
            for camera_id in (1, 2, 3)
        }
        for frame in frames.values():
            if count >= 1:
                cv2.rectangle(frame, (10, 10), (20, 20), (255, 255, 255), -1)
            if count >= 2:
                cv2.rectangle(frame, (40, 40), (50, 50), (255, 255, 255), -1)
            if count >= 3:
                cv2.rectangle(frame, (10, 55), (20, 65), (255, 255, 255), -1)
        return frames

    def test_records_up_to_three_darts_without_removing_prior_darts(self) -> None:
        camera_ids = self.recorder.start(
            name="multi-dart",
            description="Three retained darts",
            maximum_tip_error_mm=25,
            camera_ids=self.camera_ids,
            frames=self.empty_frames,
            calibrations=self.calibrations,
        )
        self.assertEqual(camera_ids, [1, 2, 3])

        for dart_index, image_point in enumerate(((15, 15), (45, 45), (15, 60)), start=1):
            self.recorder.capture("multi-dart", self._frame_with_darts(dart_index))
            label = self.recorder.label("multi-dart", 1, *image_point)
            self.assertEqual(label["dartIndex"], dart_index)
            self.assertEqual(label["targetBoardMm"], {"x": image_point[0], "y": image_point[1]})
            self.assertEqual(label["canAddAnother"], dart_index < 3)

        with self.assertRaises(RuntimeError):
            self.recorder.capture("multi-dart", self._frame_with_darts(3))

        result = self.recorder.finish("multi-dart")
        fixture_dir = Path(result["folder"])
        manifest = json.loads((fixture_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(result["dartCount"], 3)
        self.assertRegex(manifest["recordedAtUtc"], r"^\d{4}-\d{2}-\d{2}T.*\+00:00$")
        self.assertTrue((fixture_dir / "empty" / "camera-1.jpg").exists())
        self.assertEqual(len(manifest["darts"]), 3)

        second_dart_before = cv2.imread(
            str(fixture_dir / "dart-02" / "before" / "camera-1.jpg")
        )
        self.assertGreater(int(second_dart_before[15, 15, 0]), 200)
        self.assertLess(int(second_dart_before[45, 45, 0]), 10)

        third_dart_before = cv2.imread(
            str(fixture_dir / "dart-03" / "before" / "camera-1.jpg")
        )
        self.assertGreater(int(third_dart_before[15, 15, 0]), 200)
        self.assertGreater(int(third_dart_before[45, 45, 0]), 200)
        self.assertLess(int(third_dart_before[15, 60, 0]), 10)

    def test_fixture_name_rejects_path_components(self) -> None:
        with self.assertRaisesRegex(ValueError, "lowercase slug"):
            self.recorder.start(
                name="..\\escape",
                description="bad path",
                maximum_tip_error_mm=25,
                camera_ids=self.camera_ids,
                frames=self.empty_frames,
                calibrations=self.calibrations,
            )

    def test_cannot_finish_while_a_throw_is_waiting_for_its_label(self) -> None:
        self.recorder.start(
            name="unlabeled",
            description="",
            maximum_tip_error_mm=25,
            camera_ids=self.camera_ids,
            frames=self.empty_frames,
            calibrations=self.calibrations,
        )
        self.recorder.capture("unlabeled", self._frame_with_darts(1))

        with self.assertRaisesRegex(RuntimeError, "Label the captured dart"):
            self.recorder.finish("unlabeled")

    def test_board_label_saves_exact_manual_coordinates(self) -> None:
        self.recorder.start(
            name="board-label",
            description="",
            maximum_tip_error_mm=25,
            camera_ids=self.camera_ids,
            frames=self.empty_frames,
            calibrations=self.calibrations,
        )
        self.recorder.capture("board-label", self._frame_with_darts(1))

        with self.assertRaisesRegex(ValueError, "every camera"):
            self.recorder.label_board("board-label", -3.5, 51.8, {1: True})

        visibility = {1: True, 2: False, 3: True}
        result = self.recorder.label_board("board-label", -3.5, 51.8, visibility)

        self.assertEqual(result["targetBoardMm"], {"x": -3.5, "y": 51.8})
        fixture = self.recorder.finish("board-label")
        manifest = json.loads(Path(fixture["manifestPath"]).read_text(encoding="utf-8"))
        dart = manifest["darts"][0]
        self.assertEqual(dart["labelSource"], "manual_board")
        self.assertNotIn("labeledCameraId", dart)
        self.assertEqual(
            {view["cameraId"]: view["tipVisible"] for view in dart["views"]},
            visibility,
        )

    def test_board_label_rejects_points_outside_scoring_surface(self) -> None:
        self.recorder.start(
            name="outside-board",
            description="",
            maximum_tip_error_mm=25,
            camera_ids=self.camera_ids,
            frames=self.empty_frames,
            calibrations=self.calibrations,
        )
        self.recorder.capture("outside-board", self._frame_with_darts(1))

        with self.assertRaisesRegex(ValueError, "scoring surface"):
            self.recorder.label_board("outside-board", 0, 171, {1: True, 2: True, 3: True})

        result = self.recorder.label_board(
            "outside-board",
            0,
            100,
            {1: True, 2: True, 3: True},
        )
        self.assertEqual(result["targetBoardMm"], {"x": 0, "y": 100})

    def test_records_no_dart_transition_as_a_negative_sample(self) -> None:
        self.recorder.start(
            name="negative-sample",
            description="Lighting movement without a dart",
            maximum_tip_error_mm=25,
            camera_ids=self.camera_ids,
            frames=self.empty_frames,
            calibrations=self.calibrations,
        )
        negative_frames = self._frame_with_darts(0)
        for frame in negative_frames.values():
            frame[5:15, 60:70] = 255

        result = self.recorder.capture_negative("negative-sample", negative_frames)
        self.assertEqual(result["sampleIndex"], 1)
        self.assertEqual(result["cameraIds"], [1, 2, 3])

        positive_frames = self._frame_with_darts(1)
        for frame in positive_frames.values():
            frame[5:15, 60:70] = 255
        self.recorder.capture("negative-sample", positive_frames)
        self.recorder.label("negative-sample", 1, 15, 15)
        finished = self.recorder.finish("negative-sample")
        self.assertEqual(finished["negativeTransitionCount"], 1)

        fixture_dir = Path(finished["folder"])
        manifest = json.loads((fixture_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["negativeTransitions"][0]["label"], "no_new_dart")
        before_dart = cv2.imread(
            str(fixture_dir / "dart-01" / "before" / "camera-1.jpg")
        )
        self.assertGreater(int(before_dart[10, 65, 0]), 200)


if __name__ == "__main__":
    unittest.main()
