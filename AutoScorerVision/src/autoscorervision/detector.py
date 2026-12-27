from collections.abc import Callable
from dataclasses import dataclass

import cv2
import numpy as np


@dataclass(frozen=True)
class ChangedRegion:
    x: int
    y: int
    width: int
    height: int
    area: float


@dataclass(frozen=True)
class DartTipCandidate:
    image_x: float
    image_y: float
    x: int
    y: int
    width: int
    height: int
    length_px: float
    aspect_ratio: float
    taper_ratio: float
    shape_score: float
    method: str = "tapered-contour"


class FrameChangeDetector:
    """Find image regions that changed from a manually captured reference."""

    def __init__(self, minimum_area: float = 30.0, threshold: int = 32) -> None:
        self._minimum_area = minimum_area
        self._threshold = threshold
        self._baselines: dict[int, np.ndarray] = {}

    def set_baseline(self, camera_id: int, frame: np.ndarray) -> None:
        self.set_baselines({camera_id: frame})

    def set_baselines(self, frames: dict[int, np.ndarray]) -> None:
        converted = {
            camera_id: self._to_gray(frame)
            for camera_id, frame in frames.items()
        }
        self._baselines.update(converted)

    def has_baseline(self, camera_id: int) -> bool:
        return camera_id in self._baselines

    def get_baseline(self, camera_id: int) -> np.ndarray | None:
        baseline = self._baselines.get(camera_id)
        return None if baseline is None else baseline.copy()

    def detect(self, camera_id: int, frame: np.ndarray) -> list[ChangedRegion]:
        mask = self._change_mask(camera_id, frame)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        regions = []
        for contour in contours:
            area = float(cv2.contourArea(contour))
            if area < self._minimum_area:
                continue
            x, y, width, height = cv2.boundingRect(contour)
            regions.append(ChangedRegion(x, y, width, height, area))
        return sorted(regions, key=lambda region: region.area, reverse=True)

    def detect_dart_tip_candidates(
        self,
        camera_id: int,
        frame: np.ndarray,
        project_to_board: Callable[[float, float], dict[str, float]] | None = None,
    ) -> list[DartTipCandidate]:
        mask = self._change_mask(camera_id, frame)
        if project_to_board is not None:
            shaft_candidates = self._detect_shaft_candidates(
                frame,
                mask,
                project_to_board,
            )
            if shaft_candidates:
                return shaft_candidates

        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        candidates = []
        for contour in contours:
            area = float(cv2.contourArea(contour))
            if area < max(self._minimum_area, 60):
                continue

            x, y, width, height = cv2.boundingRect(contour)
            frame_height, frame_width = mask.shape
            if (
                x <= 1
                or y <= 1
                or x + width >= frame_width - 1
                or y + height >= frame_height - 1
            ):
                continue

            rect = cv2.minAreaRect(contour)
            rect_width, rect_height = rect[1]
            short_side = min(rect_width, rect_height)
            long_side = max(rect_width, rect_height)
            if long_side < 35 or short_side < 2:
                continue
            aspect_ratio = long_side / short_side
            if aspect_ratio < 2.2:
                continue

            contour_points = contour.reshape(-1, 2).astype(np.float64)
            center = contour_points.mean(axis=0)
            _, eigenvectors, _ = cv2.PCACompute2(contour_points, mean=None)
            axis = eigenvectors[0]
            projections = (contour_points - center) @ axis
            low, high = np.percentile(projections, [1, 99])
            length = float(high - low)
            if length < 35:
                continue

            perpendicular = np.array([-axis[1], axis[0]])
            cross_section = (contour_points - center) @ perpendicular
            sample_depth = length * 0.22
            low_end = projections <= low + sample_depth
            high_end = projections >= high - sample_depth
            if low_end.sum() < 4 or high_end.sum() < 4:
                continue

            low_width = float(np.percentile(cross_section[low_end], 95) - np.percentile(cross_section[low_end], 5))
            high_width = float(np.percentile(cross_section[high_end], 95) - np.percentile(cross_section[high_end], 5))
            narrow_width = min(low_width, high_width)
            wide_width = max(low_width, high_width)
            taper_ratio = (wide_width + 1.0) / (narrow_width + 1.0)
            if taper_ratio < 1.3:
                continue

            tip_projection = low if low_width < high_width else high
            tip = center + axis * tip_projection
            shape_score = self._tip_shape_score(aspect_ratio, taper_ratio)
            candidates.append(
                DartTipCandidate(
                    image_x=float(tip[0]),
                    image_y=float(tip[1]),
                    x=x,
                    y=y,
                    width=width,
                    height=height,
                    length_px=length,
                    aspect_ratio=float(aspect_ratio),
                    taper_ratio=float(taper_ratio),
                    shape_score=float(shape_score),
                )
            )

        candidates.sort(key=lambda candidate: candidate.shape_score, reverse=True)
        distinct = []
        for candidate in candidates:
            if any(
                np.hypot(candidate.image_x - existing.image_x, candidate.image_y - existing.image_y) < 24
                for existing in distinct
            ):
                continue
            distinct.append(candidate)
        return distinct

    @staticmethod
    def _detect_shaft_candidates(
        frame: np.ndarray,
        change_mask: np.ndarray,
        project_to_board: Callable[[float, float], dict[str, float]],
    ) -> list[DartTipCandidate]:
        gray = FrameChangeDetector._to_gray(frame)
        edges = cv2.Canny(gray, 50, 150)
        lines = cv2.HoughLinesP(
            edges,
            rho=1,
            theta=np.pi / 180,
            threshold=35,
            minLineLength=25,
            maxLineGap=12,
        )
        if lines is None:
            return []

        support = cv2.dilate(
            change_mask,
            cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (17, 17)),
        )
        distance_from_change = cv2.distanceTransform(
            cv2.bitwise_not(change_mask),
            cv2.DIST_L2,
            3,
        )
        segments = []
        for line in lines:
            x1, y1, x2, y2 = (int(value) for value in line[0])
            length = float(np.hypot(x2 - x1, y2 - y1))
            if length < 25 or length > 250:
                continue

            sample_count = max(2, int(length))
            sample_x = np.rint(np.linspace(x1, x2, sample_count)).astype(int)
            sample_y = np.rint(np.linspace(y1, y2, sample_count)).astype(int)
            support_ratio = float(np.mean(support[sample_y, sample_x] > 0))
            if support_ratio < 0.25:
                continue

            endpoints = np.array([[x1, y1], [x2, y2]], dtype=np.float64)
            axis = (endpoints[1] - endpoints[0]) / length
            midpoint = endpoints.mean(axis=0)
            segments.append((endpoints, axis, midpoint, length, support_ratio))

        candidates = []
        for seed in segments:
            matching = []
            for segment in segments:
                if abs(float(seed[1] @ segment[1])) < np.cos(np.deg2rad(8)):
                    continue
                delta = segment[2] - seed[2]
                perpendicular_distance = abs(
                    delta[0] * seed[1][1] - delta[1] * seed[1][0]
                )
                if perpendicular_distance < 12:
                    matching.append(segment)
            points = np.vstack([segment[0] for segment in matching])
            center = points.mean(axis=0)
            _, eigenvectors, _ = cv2.PCACompute2(
                points.astype(np.float32),
                mean=None,
            )
            axis = eigenvectors[0].astype(np.float64)
            projections = (points - center) @ axis
            low, high = float(projections.min()), float(projections.max())
            span = high - low
            if span < 65:
                continue
            first = center + axis * low
            second = center + axis * high

            try:
                first_board = project_to_board(float(first[0]), float(first[1]))
                second_board = project_to_board(float(second[0]), float(second[1]))
            except ValueError:
                continue
            first_radius = float(np.hypot(first_board["x"], first_board["y"]))
            second_radius = float(np.hypot(second_board["x"], second_board["y"]))
            if first_radius <= 180 and second_radius > 180:
                tip = first
                tip_radius = first_radius
            elif second_radius <= 180 and first_radius > 180:
                tip = second
                tip_radius = second_radius
            else:
                continue

            tip_x, tip_y = int(round(tip[0])), int(round(tip[1]))
            if not (0 <= tip_x < distance_from_change.shape[1] and 0 <= tip_y < distance_from_change.shape[0]):
                continue
            change_distance = float(distance_from_change[tip_y, tip_x])
            if change_distance > 35:
                continue

            support_ratio = float(np.mean([segment[4] for segment in matching]))
            proximity_score = 1.0 - change_distance / 35
            score = (
                0.4 * min(1.0, span / 400)
                + 0.4 * support_ratio
                + 0.2 * proximity_score
            )
            left = int(round(min(first[0], second[0])))
            top = int(round(min(first[1], second[1])))
            right = int(round(max(first[0], second[0])))
            bottom = int(round(max(first[1], second[1])))
            candidates.append(
                DartTipCandidate(
                    image_x=float(tip[0]),
                    image_y=float(tip[1]),
                    x=left,
                    y=top,
                    width=right - left + 1,
                    height=bottom - top + 1,
                    length_px=span,
                    aspect_ratio=span / max(1.0, min(right - left + 1, bottom - top + 1)),
                    taper_ratio=1.0,
                    shape_score=float(score),
                    method="shaft-line",
                )
            )

        candidates.sort(key=lambda candidate: candidate.shape_score, reverse=True)
        distinct = []
        for candidate in candidates:
            if any(
                np.hypot(candidate.image_x - existing.image_x, candidate.image_y - existing.image_y) < 20
                for existing in distinct
            ):
                continue
            distinct.append(candidate)
        return distinct

    @staticmethod
    def _tip_shape_score(aspect_ratio: float, taper_ratio: float) -> float:
        score = min(1.0, max(0.0, (aspect_ratio - 2.0) / 4.0)) * 0.4
        score += min(1.0, max(0.0, (taper_ratio - 1.0) / 2.0)) * 0.6
        return score

    def _change_mask(self, camera_id: int, frame: np.ndarray) -> np.ndarray:
        baseline = self._baselines.get(camera_id)
        if baseline is None:
            raise ValueError(f"No baseline captured for camera {camera_id}")

        current = self._to_gray(frame)
        if current.shape != baseline.shape:
            raise ValueError("Current frame dimensions differ from the baseline")

        difference = cv2.absdiff(baseline, current)
        difference = cv2.GaussianBlur(difference, (5, 5), 0)
        _, mask = cv2.threshold(difference, self._threshold, 255, cv2.THRESH_BINARY)
        kernel = np.ones((3, 3), dtype=np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
        return mask

    @staticmethod
    def _to_gray(frame: np.ndarray) -> np.ndarray:
        if frame.ndim == 2:
            return frame.copy()
        if frame.ndim == 3 and frame.shape[2] == 3:
            return cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        raise ValueError("Frame must be grayscale or a 3-channel BGR image")
