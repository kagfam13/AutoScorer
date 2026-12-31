from collections.abc import Mapping, Sequence
from itertools import combinations, product
import math
from statistics import median


_DEFAULT_TOLERANCE_MM = 25.0
_MAX_COMBINATIONS = 5000


def select_consistent_candidates(
    candidates_by_camera: Mapping[int, Sequence[Mapping[str, float]]],
    tolerance_mm: float = _DEFAULT_TOLERANCE_MM,
) -> dict[int, int]:
    """Choose one ranked candidate per camera for the largest agreeing set of cameras.

    A camera's top candidate is sometimes a spurious line while its second or
    third is the real tip; considering a few candidates per camera finds the
    combination the cameras agree on. Returns camera id -> index into that
    camera's ranked list, only for cameras in the chosen set (at least two), or
    an empty dict. Larger sets win, then better-ranked candidates, then a
    tighter spread. Each candidate is a board point with "x" and "y".
    """
    if not math.isfinite(tolerance_mm) or tolerance_mm <= 0:
        raise ValueError("Fusion tolerance must be a positive finite distance")
    cameras = sorted(camera_id for camera_id, found in candidates_by_camera.items() if found)
    for size in range(len(cameras), 1, -1):
        best: tuple[float, dict[int, int]] | None = None
        for subset in combinations(cameras, size):
            ranges = [range(len(candidates_by_camera[camera_id])) for camera_id in subset]
            if math.prod(len(r) for r in ranges) > _MAX_COMBINATIONS:
                continue
            for picks in product(*ranges):
                points = [
                    candidates_by_camera[camera_id][index]
                    for camera_id, index in zip(subset, picks)
                ]
                spread = max(
                    math.hypot(a["x"] - b["x"], a["y"] - b["y"])
                    for a, b in combinations(points, 2)
                )
                if spread > tolerance_mm:
                    continue
                cost = sum(picks) + spread / tolerance_mm
                if best is None or cost < best[0]:
                    best = (cost, dict(zip(subset, picks)))
        if best is not None:
            return best[1]
    return {}


def fuse_board_predictions(
    camera_results: list[dict[str, object]],
    tolerance_mm: float = _DEFAULT_TOLERANCE_MM,
) -> dict[str, object]:
    if not math.isfinite(tolerance_mm) or tolerance_mm <= 0:
        raise ValueError("Fusion tolerance must be a positive finite distance")

    points = []
    for result in camera_results:
        board_point = result.get("boardMm")
        if result.get("status") != "candidate" or not isinstance(board_point, dict):
            continue
        x, y = board_point.get("x"), board_point.get("y")
        if (
            not isinstance(x, (int, float))
            or isinstance(x, bool)
            or not math.isfinite(x)
            or not isinstance(y, (int, float))
            or isinstance(y, bool)
            or not math.isfinite(y)
        ):
            continue
        points.append((int(result["cameraId"]), float(x), float(y)))

    if not points:
        return {
            "status": "no_candidates",
            "boardMm": None,
            "cameraIds": [],
            "outlierCameraIds": [],
            "maxDisagreementMm": None,
            "toleranceMm": tolerance_mm,
            "reviewRequired": True,
            "detail": "No calibrated camera candidate is available to combine",
        }

    if len(points) == 1:
        return {
            "status": "single_view",
            "boardMm": None,
            "cameraIds": [points[0][0]],
            "outlierCameraIds": [],
            "maxDisagreementMm": None,
            "toleranceMm": tolerance_mm,
            "reviewRequired": True,
            "detail": "Only one calibrated camera produced a candidate",
        }

    camera_ids = {point[0] for point in points}
    if len(camera_ids) != len(points):
        raise ValueError("Only one board prediction per camera can be fused")

    clusters = set()
    for size in range(len(points), 1, -1):
        for group in combinations(points, size):
            if all(
                math.hypot(first[1] - second[1], first[2] - second[2])
                <= tolerance_mm
                for first, second in combinations(group, 2)
            ):
                clusters.add(tuple(sorted(point[0] for point in group)))
    largest_size = max((len(cluster) for cluster in clusters), default=1)
    largest_clusters = [
        cluster for cluster in clusters if len(cluster) == largest_size
    ]
    all_disagreements = [
        math.hypot(first[1] - second[1], first[2] - second[2])
        for first, second in combinations(points, 2)
    ]
    max_disagreement = max(all_disagreements)

    if not largest_clusters or largest_size < 2 or len(largest_clusters) != 1:
        return {
            "status": "disagreement",
            "boardMm": None,
            "cameraIds": [],
            "outlierCameraIds": sorted(camera_ids),
            "maxDisagreementMm": max_disagreement,
            "toleranceMm": tolerance_mm,
            "reviewRequired": True,
            "detail": "Camera estimates do not establish a unique agreeing pair",
        }

    agreeing_ids = list(largest_clusters[0])
    agreeing_points = [point for point in points if point[0] in agreeing_ids]
    fused_point = {
        "x": float(median(point[1] for point in agreeing_points)),
        "y": float(median(point[2] for point in agreeing_points)),
    }
    inlier_disagreements = [
        math.hypot(first[1] - second[1], first[2] - second[2])
        for first, second in combinations(agreeing_points, 2)
    ]
    outliers = sorted(camera_ids - set(agreeing_ids))
    return {
        "status": "outlier_review" if outliers else "agreement",
        "boardMm": fused_point,
        "cameraIds": agreeing_ids,
        "outlierCameraIds": outliers,
        "maxDisagreementMm": max(inlier_disagreements, default=0.0),
        "toleranceMm": tolerance_mm,
        "reviewRequired": True,
        "detail": (
            "An outlier camera was excluded; review the estimate"
            if outliers
            else "Camera estimates agree; manual review is still required"
        ),
    }
