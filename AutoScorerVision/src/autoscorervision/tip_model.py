from dataclasses import dataclass
import json
from pathlib import Path

import cv2
import numpy as np


_PATCH_SIZE = 64
_PATCH_RADIUS = _PATCH_SIZE // 2
_CHANGE_THRESHOLD = 32


@dataclass(frozen=True)
class TipModelCandidate:
    image_x: float
    image_y: float
    score: float


def _hog_descriptor() -> cv2.HOGDescriptor:
    return cv2.HOGDescriptor(
        (_PATCH_SIZE, _PATCH_SIZE),
        (16, 16),
        (8, 8),
        (8, 8),
        9,
    )


def difference_image(before: np.ndarray, after: np.ndarray) -> np.ndarray:
    before_gray = _to_gray(before)
    after_gray = _to_gray(after)
    if before_gray.shape != after_gray.shape:
        raise ValueError("Before and after images must have matching dimensions")

    difference = cv2.absdiff(before_gray, after_gray)
    difference = cv2.GaussianBlur(difference, (5, 5), 0)
    _, difference = cv2.threshold(
        difference,
        _CHANGE_THRESHOLD,
        255,
        cv2.THRESH_BINARY,
    )
    kernel = np.ones((3, 3), dtype=np.uint8)
    difference = cv2.morphologyEx(difference, cv2.MORPH_OPEN, kernel)
    return cv2.morphologyEx(difference, cv2.MORPH_CLOSE, kernel)


def _to_gray(image: np.ndarray) -> np.ndarray:
    if image.ndim == 2:
        return image
    if image.ndim == 3 and image.shape[2] == 3:
        return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    raise ValueError("Image must be grayscale or a 3-channel BGR image")


def _patch(difference: np.ndarray, center_x: int, center_y: int) -> np.ndarray:
    padded = cv2.copyMakeBorder(
        difference,
        _PATCH_RADIUS,
        _PATCH_RADIUS,
        _PATCH_RADIUS,
        _PATCH_RADIUS,
        cv2.BORDER_REFLECT_101,
    )
    left = center_x
    top = center_y
    return padded[top:top + _PATCH_SIZE, left:left + _PATCH_SIZE]


def _feature_at(
    descriptor: cv2.HOGDescriptor,
    difference: np.ndarray,
    center_x: int,
    center_y: int,
) -> np.ndarray:
    feature = descriptor.compute(_patch(difference, center_x, center_y))
    if feature is None:
        raise ValueError("Could not compute HOG features for image patch")
    return feature.reshape(-1).astype(np.float32)


class HogDartTipModel:
    """Localizes a tip within changed regions; its SVM score is not a probability."""

    def __init__(
        self,
        svm: cv2.ml_SVM,
        score_sign: float,
        score_threshold: float,
    ) -> None:
        self._svm = svm
        self._score_sign = score_sign
        self._score_threshold = score_threshold
        self._descriptor = _hog_descriptor()

    @classmethod
    def load(cls, model_directory: Path) -> "HogDartTipModel":
        model_directory = model_directory.resolve()
        try:
            metadata = json.loads(
                (model_directory / "metadata.json").read_text(encoding="utf-8")
            )
            svm = cv2.ml.SVM_load(str(model_directory / "model.yml"))
            score_sign = float(metadata["scoreSign"])
            score_threshold = float(metadata["scoreThreshold"])
        except (OSError, cv2.error, KeyError, TypeError, ValueError) as error:
            raise ValueError(f"Could not load tip model from {model_directory}") from error
        if not svm.isTrained() or score_sign not in (-1.0, 1.0):
            raise ValueError(f"Tip model is invalid: {model_directory}")
        return cls(svm, score_sign, score_threshold)

    def score_candidates(
        self,
        before: np.ndarray,
        after: np.ndarray,
        stride: int = 8,
    ) -> list[TipModelCandidate]:
        if stride < 1:
            raise ValueError("Candidate scan stride must be positive")
        difference = difference_image(before, after)
        changed = cv2.dilate(
            difference,
            cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (13, 13)),
        )
        contours, _ = cv2.findContours(
            changed,
            cv2.RETR_EXTERNAL,
            cv2.CHAIN_APPROX_SIMPLE,
        )
        centers = set()
        for contour in contours:
            if cv2.contourArea(contour) < 3:
                continue
            x, y, box_width, box_height = cv2.boundingRect(contour)
            for center_y in range(y, y + box_height, stride):
                for center_x in range(x, x + box_width, stride):
                    if changed[center_y, center_x] > 0:
                        centers.add((center_x, center_y))

        if not centers:
            return []

        features = np.vstack(
            [
                _feature_at(self._descriptor, difference, center_x, center_y)
                for center_x, center_y in sorted(centers)
            ]
        )
        _, raw_scores = self._svm.predict(
            features,
            flags=cv2.ml.STAT_MODEL_RAW_OUTPUT,
        )
        candidates = [
            TipModelCandidate(
                image_x=float(center_x),
                image_y=float(center_y),
                score=float(raw_score) * self._score_sign,
            )
            for (center_x, center_y), raw_score in zip(
                sorted(centers),
                raw_scores.reshape(-1),
                strict=True,
            )
        ]
        candidates.sort(key=lambda candidate: candidate.score, reverse=True)

        distinct = []
        for candidate in candidates:
            if candidate.score < self._score_threshold:
                break
            if any(
                np.hypot(
                    candidate.image_x - previous.image_x,
                    candidate.image_y - previous.image_y,
                ) < 20
                for previous in distinct
            ):
                continue
            distinct.append(candidate)
        return distinct

    def predict(
        self,
        before: np.ndarray,
        after: np.ndarray,
        stride: int = 8,
    ) -> TipModelCandidate | None:
        candidates = self.score_candidates(before, after, stride)
        return candidates[0] if candidates else None
