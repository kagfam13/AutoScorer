import json
from pathlib import Path
import tempfile
import unittest

import cv2
import numpy as np

from autoscorervision.tip_model import HogDartTipModel, _hog_descriptor


def _trained_svm() -> cv2.ml_SVM:
    descriptor = _hog_descriptor()
    empty_patch = np.zeros((64, 64), dtype=np.uint8)
    line_patch = empty_patch.copy()
    cv2.line(line_patch, (8, 32), (56, 32), 255, 4)
    features = np.vstack(
        [
            descriptor.compute(empty_patch).reshape(-1),
            descriptor.compute(line_patch).reshape(-1),
            descriptor.compute(empty_patch).reshape(-1),
            descriptor.compute(line_patch).reshape(-1),
        ]
    ).astype(np.float32)
    labels = np.asarray([-1, 1, -1, 1], dtype=np.int32)
    svm = cv2.ml.SVM_create()
    svm.setType(cv2.ml.SVM_C_SVC)
    svm.setKernel(cv2.ml.SVM_LINEAR)
    if not svm.train(features, cv2.ml.ROW_SAMPLE, labels):
        raise RuntimeError("Could not train test SVM")
    return svm


class HogDartTipModelTests(unittest.TestCase):
    def test_returns_no_candidate_for_unchanged_images(self) -> None:
        model = HogDartTipModel(_trained_svm(), score_sign=1.0, score_threshold=0.0)
        image = np.zeros((96, 128, 3), dtype=np.uint8)

        self.assertIsNone(model.predict(image, image.copy()))

    def test_scans_changed_regions_for_ranked_candidates(self) -> None:
        model = HogDartTipModel(
            _trained_svm(),
            score_sign=1.0,
            score_threshold=-float("inf"),
        )
        before = np.zeros((96, 128, 3), dtype=np.uint8)
        after = before.copy()
        cv2.line(after, (12, 48), (116, 48), (255, 255, 255), 4)

        candidates = model.score_candidates(before, after)

        self.assertTrue(candidates)
        self.assertGreaterEqual(
            candidates[0].score,
            candidates[-1].score,
        )

    def test_rejects_mismatched_images_and_invalid_stride(self) -> None:
        model = HogDartTipModel(_trained_svm(), score_sign=1.0, score_threshold=0.0)
        before = np.zeros((96, 128, 3), dtype=np.uint8)
        after = np.zeros((80, 128, 3), dtype=np.uint8)
        with self.assertRaisesRegex(ValueError, "matching dimensions"):
            model.predict(before, after)
        with self.assertRaisesRegex(ValueError, "stride must be positive"):
            model.predict(before, before.copy(), stride=0)

    def test_loads_saved_model_and_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            model_directory = Path(temp_dir)
            _trained_svm().save(str(model_directory / "model.yml"))
            (model_directory / "metadata.json").write_text(
                json.dumps({"scoreSign": -1.0, "scoreThreshold": 0.25}),
                encoding="utf-8",
            )

            model = HogDartTipModel.load(model_directory)

            unchanged = np.zeros((96, 128, 3), dtype=np.uint8)
            self.assertIsNone(model.predict(unchanged, unchanged.copy()))


if __name__ == "__main__":
    unittest.main()
