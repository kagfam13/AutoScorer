from argparse import ArgumentParser
import json
import math
from pathlib import Path
import random
import sys
import tempfile

import cv2
import numpy as np

from autoscorervision.export_training_data import export_training_data
from autoscorervision.tip_model import (
    HogDartTipModel,
    _feature_at,
    _hog_descriptor,
    difference_image,
)


_POSITIVE_JITTER = ((0, 0), (-4, 0), (4, 0), (0, -4), (0, 4))
_MIN_FLIGHT_NEGATIVE_DISTANCE_PX = 68
_FLIGHT_NEGATIVE_CENTERS_PER_VIEW = 5


def _read_split(dataset_directory: Path, split: str) -> list[dict[str, object]]:
    path = dataset_directory / f"{split}.jsonl"
    try:
        return [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Could not read dataset split: {path}") from error


def _load_pair(
    sample: dict[str, object],
    fixture_root: Path,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    before_path = fixture_root / str(sample["beforeImage"])
    after_path = fixture_root / str(sample["afterImage"])
    before = cv2.imread(str(before_path))
    after = cv2.imread(str(after_path))
    if before is None:
        raise ValueError(f"Could not read fixture image: {before_path}")
    if after is None:
        raise ValueError(f"Could not read fixture image: {after_path}")
    return before, after, difference_image(before, after)


def _background_centers(
    difference: np.ndarray,
    target: tuple[int, int] | None,
    rng: random.Random,
    count: int,
) -> list[tuple[int, int]]:
    height, width = difference.shape
    centers = []
    for _ in range(count * 30):
        x = rng.randrange(width)
        y = rng.randrange(height)
        if target is not None and math.hypot(x - target[0], y - target[1]) < 64:
            continue
        if difference[y, x] != 0:
            continue
        centers.append((x, y))
        if len(centers) == count:
            break
    return centers


def _hard_negative_centers(
    difference: np.ndarray,
    target: tuple[int, int],
    rng: random.Random,
    count: int,
) -> list[tuple[int, int]]:
    y_coords, x_coords = np.nonzero(difference)
    if not len(x_coords):
        return []
    distances = np.hypot(x_coords - target[0], y_coords - target[1])
    candidates = [
        (int(x), int(y))
        for x, y in zip(x_coords[distances >= 18], y_coords[distances >= 18], strict=True)
    ]
    return rng.sample(candidates, min(count, len(candidates)))


def _flight_region_centers(
    difference: np.ndarray,
    target: tuple[int, int],
    region_data: dict[str, object],
    sample_id: object,
) -> list[tuple[int, int]]:
    x, y, width, height = (
        region_data.get("x"),
        region_data.get("y"),
        region_data.get("width"),
        region_data.get("height"),
    )
    if (
        not all(
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            for value in (x, y, width, height)
        )
        or width <= 0
        or height <= 0
        or x < 0
        or y < 0
        or x + width > difference.shape[1]
        or y + height > difference.shape[0]
    ):
        raise ValueError(f"Flight region is invalid: {sample_id}")

    left, top = math.floor(x), math.floor(y)
    right = math.ceil(x + width)
    bottom = math.ceil(y + height)
    region = difference[top:bottom, left:right]
    local_y, local_x = np.nonzero(region)
    points = sorted(
        (int(px + left), int(py + top))
        for px, py in zip(local_x, local_y, strict=True)
        if max(abs(int(px + left) - target[0]), abs(int(py + top) - target[1]))
        >= _MIN_FLIGHT_NEGATIVE_DISTANCE_PX
    )
    if not points:
        raise ValueError(
            f"Flight region has no changed pixels separated from the tip: {sample_id}"
        )

    center_x = x + width / 2
    center_y = y + height / 2
    first = min(
        points,
        key=lambda point: (
            (point[0] - center_x) ** 2 + (point[1] - center_y) ** 2,
            point[1],
            point[0],
        ),
    )
    selected = [first]
    while len(selected) < min(
        _FLIGHT_NEGATIVE_CENTERS_PER_VIEW,
        len(points),
    ):
        remaining = [point for point in points if point not in selected]
        next_point = max(
            remaining,
            key=lambda point: (
                min(
                    (point[0] - chosen[0]) ** 2
                    + (point[1] - chosen[1]) ** 2
                    for chosen in selected
                ),
                -point[1],
                -point[0],
            ),
        )
        selected.append(next_point)
    return selected


def _build_training_data(
    rows: list[dict[str, object]],
    fixture_root: Path,
    seed: int,
) -> tuple[np.ndarray, np.ndarray, dict[str, int]]:
    descriptor = _hog_descriptor()
    rng = random.Random(seed)
    features: list[np.ndarray] = []
    labels: list[int] = []
    counts = {
        "dart_tip": 0,
        "no_new_dart": 0,
        "flight_hard_negative": 0,
    }

    for row in rows:
        label = row["label"]
        _, _, difference = _load_pair(row, fixture_root)
        if label == "dart_tip":
            target_data = row.get("targetImagePointPx")
            if not isinstance(target_data, dict):
                raise ValueError(f"Dart sample lacks an image-space target: {row['sampleId']}")
            target = (round(float(target_data["x"])), round(float(target_data["y"])))
            for offset_x, offset_y in _POSITIVE_JITTER:
                features.append(
                    _feature_at(
                        descriptor,
                        difference,
                        target[0] + offset_x,
                        target[1] + offset_y,
                    )
                )
                labels.append(1)
                counts["dart_tip"] += 1

            negative_centers = _hard_negative_centers(
                difference,
                target,
                rng,
                count=3,
            )
            negative_centers.extend(
                _background_centers(
                    difference,
                    target,
                    rng,
                    count=5 - len(negative_centers),
                )
            )
            for center_x, center_y in negative_centers:
                features.append(
                    _feature_at(descriptor, difference, center_x, center_y)
                )
                labels.append(-1)
                counts["no_new_dart"] += 1

            flight_region = row.get("flightImageRegionPx")
            flight_data = row.get("flightImagePointPx")
            if flight_region is not None:
                if not isinstance(flight_region, dict):
                    raise ValueError(
                        f"Flight region is invalid: {row['sampleId']}"
                    )
                flight_centers = _flight_region_centers(
                    difference,
                    target,
                    flight_region,
                    row["sampleId"],
                )
            elif flight_data is not None:
                if not isinstance(flight_data, dict):
                    raise ValueError(
                        f"Flight point is invalid: {row['sampleId']}"
                    )
                flight_x_value, flight_y_value = (
                    flight_data.get("x"),
                    flight_data.get("y"),
                )
                if (
                    not isinstance(flight_x_value, (int, float))
                    or isinstance(flight_x_value, bool)
                    or not math.isfinite(flight_x_value)
                    or not isinstance(flight_y_value, (int, float))
                    or isinstance(flight_y_value, bool)
                    or not math.isfinite(flight_y_value)
                ):
                    raise ValueError(
                        f"Flight point is invalid: {row['sampleId']}"
                    )
                flight_x = round(float(flight_x_value))
                flight_y = round(float(flight_y_value))
                if not (
                    0 <= flight_x < difference.shape[1]
                    and 0 <= flight_y < difference.shape[0]
                ):
                    raise ValueError(
                        f"Flight point is outside its image: {row['sampleId']}"
                    )
                if max(
                    abs(flight_x - target[0]),
                    abs(flight_y - target[1]),
                ) < _MIN_FLIGHT_NEGATIVE_DISTANCE_PX:
                    raise ValueError(
                        f"Flight point is too close to the tip target: {row['sampleId']}"
                    )
                flight_centers = [(flight_x, flight_y)]
            else:
                flight_centers = []

            for flight_x, flight_y in flight_centers:
                features.append(
                    _feature_at(descriptor, difference, flight_x, flight_y)
                )
                labels.append(-1)
                counts["flight_hard_negative"] += 1
        elif label == "no_new_dart":
            for center_x, center_y in _background_centers(
                difference,
                None,
                rng,
                count=1,
            ):
                features.append(
                    _feature_at(descriptor, difference, center_x, center_y)
                )
                labels.append(-1)
                counts["no_new_dart"] += 1
        else:
            raise ValueError(f"Unsupported training label: {label}")

    if not features or 1 not in labels or -1 not in labels:
        raise ValueError("Training split must contain dart and no-dart examples")
    return np.vstack(features).astype(np.float32), np.asarray(labels, dtype=np.int32), counts


def _train_svm(features: np.ndarray, labels: np.ndarray) -> tuple[cv2.ml_SVM, float]:
    positive_count = int(np.count_nonzero(labels == 1))
    negative_count = int(np.count_nonzero(labels == -1))
    svm = cv2.ml.SVM_create()
    svm.setType(cv2.ml.SVM_C_SVC)
    svm.setKernel(cv2.ml.SVM_LINEAR)
    svm.setC(0.1)
    svm.setClassWeights(
        np.asarray([[1.0], [negative_count / positive_count]], dtype=np.float32)
    )
    svm.setTermCriteria(
        (cv2.TERM_CRITERIA_MAX_ITER | cv2.TERM_CRITERIA_EPS, 2000, 1e-6)
    )
    if not svm.train(features, cv2.ml.ROW_SAMPLE, labels):
        raise ValueError("OpenCV failed to train the dart-tip SVM")

    _, raw_scores = svm.predict(features, flags=cv2.ml.STAT_MODEL_RAW_OUTPUT)
    raw_scores = raw_scores.reshape(-1)
    positive_mean = float(raw_scores[labels == 1].mean())
    negative_mean = float(raw_scores[labels == -1].mean())
    score_sign = 1.0 if positive_mean >= negative_mean else -1.0
    return svm, score_sign


def _best_candidate(
    model: HogDartTipModel,
    sample: dict[str, object],
    fixture_root: Path,
) -> tuple[float, float, float] | None:
    before, after, _ = _load_pair(sample, fixture_root)
    candidate = model.predict(before, after)
    if candidate is None:
        return None
    return candidate.image_x, candidate.image_y, candidate.score


def _evaluate(
    rows: list[dict[str, object]],
    fixture_root: Path,
    model: HogDartTipModel,
    score_threshold: float,
) -> dict[str, object]:
    positive_count = 0
    detected_count = 0
    errors_px = []
    errors_mm = []
    error_when_detected = []
    error_when_detected_mm = []
    within_16_px = 0
    within_32_px = 0
    within_5_mm = 0
    within_10_mm = 0
    negative_count = 0
    false_positive_count = 0
    negative_pairs_with_changes = 0
    homographies: dict[tuple[str, int], np.ndarray] = {}

    for row in rows:
        candidate = _best_candidate(model, row, fixture_root)
        if row["label"] == "dart_tip":
            positive_count += 1
            target = row["targetImagePointPx"]
            if candidate is None:
                continue
            error = math.hypot(
                candidate[0] - float(target["x"]),
                candidate[1] - float(target["y"]),
            )
            errors_px.append(error)
            fixture_name = str(row["fixture"])
            camera_id = int(row["cameraId"])
            key = (fixture_name, camera_id)
            if key not in homographies:
                manifest_path = fixture_root / fixture_name / "manifest.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                camera = next(
                    camera
                    for camera in manifest["cameras"]
                    if camera["cameraId"] == camera_id
                )
                homographies[key] = np.asarray(
                    camera["homography"],
                    dtype=np.float64,
                )
            predicted_board = homographies[key] @ np.asarray(
                [candidate[0], candidate[1], 1.0],
                dtype=np.float64,
            )
            target_board = row["targetBoardMm"]
            if (
                not np.isfinite(predicted_board).all()
                or abs(float(predicted_board[2])) < 1e-10
            ):
                raise ValueError(f"Could not project test candidate: {row['sampleId']}")
            board_error = math.hypot(
                float(predicted_board[0] / predicted_board[2])
                - float(target_board["x"]),
                float(predicted_board[1] / predicted_board[2])
                - float(target_board["y"]),
            )
            errors_mm.append(board_error)
            if error <= 16:
                within_16_px += 1
            if error <= 32:
                within_32_px += 1
            if board_error <= 5:
                within_5_mm += 1
            if board_error <= 10:
                within_10_mm += 1
            if candidate[2] >= score_threshold:
                detected_count += 1
                error_when_detected.append(error)
                error_when_detected_mm.append(board_error)
        else:
            negative_count += 1
            if candidate is not None and candidate[2] >= score_threshold:
                false_positive_count += 1
            before, after, difference = _load_pair(row, fixture_root)
            del before, after
            if np.count_nonzero(difference) > 0:
                negative_pairs_with_changes += 1

    return {
        "positiveViews": positive_count,
        "detectedPositiveViews": detected_count,
        "positiveRecall": detected_count / positive_count if positive_count else None,
        "medianLocalizationErrorPx": (
            float(np.median(errors_px)) if errors_px else None
        ),
        "medianLocalizationErrorMm": (
            float(np.median(errors_mm)) if errors_mm else None
        ),
        "medianDetectedLocalizationErrorPx": (
            float(np.median(error_when_detected)) if error_when_detected else None
        ),
        "medianDetectedLocalizationErrorMm": (
            float(np.median(error_when_detected_mm))
            if error_when_detected_mm
            else None
        ),
        "localizedWithin16Px": within_16_px,
        "localizedWithin32Px": within_32_px,
        "localizedWithin5Mm": within_5_mm,
        "localizedWithin10Mm": within_10_mm,
        "noDartViews": negative_count,
        "falsePositiveNoDartViews": false_positive_count,
        "noDartViewsWithAnyPixelChanges": negative_pairs_with_changes,
        "scoreThreshold": score_threshold,
    }


def train_tip_model(
    fixture_root: Path,
    output_directory: Path,
    seed: int = 42,
) -> dict[str, object]:
    fixture_root = fixture_root.resolve()
    output_directory = output_directory.resolve()
    if output_directory == fixture_root or fixture_root in output_directory.parents:
        raise ValueError("Model output directory must be outside the fixture directory")

    output_directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="autoscorer-tip-training-") as temp_path:
        dataset_directory = Path(temp_path) / "dataset"
        exported_summary = export_training_data(fixture_root, dataset_directory, seed)
        dataset_summary = {
            key: value
            for key, value in exported_summary.items()
            if key != "outputDirectory"
        }
        train_rows = _read_split(dataset_directory, "train")
        validation_rows = _read_split(dataset_directory, "validation")
        test_rows = _read_split(dataset_directory, "test")
        if not any(row["label"] == "dart_tip" for row in validation_rows):
            raise ValueError("Validation split must contain visible dart views")
        if not any(row["label"] == "dart_tip" for row in test_rows):
            raise ValueError("Test split must contain visible dart views")

        features, labels, training_example_counts = _build_training_data(
            train_rows,
            fixture_root,
            seed,
        )
        svm, score_sign = _train_svm(features, labels)
        provisional_model = HogDartTipModel(svm, score_sign, -float("inf"))
        validation_top_scores = [
            candidate[2]
            for row in validation_rows
            if row["label"] == "dart_tip"
            and (candidate := _best_candidate(provisional_model, row, fixture_root))
            is not None
        ]
        if not validation_top_scores:
            raise ValueError("The model found no candidates in validation views")

        score_threshold = float(np.quantile(validation_top_scores, 0.05))
        model = HogDartTipModel(svm, score_sign, score_threshold)
        validation_metrics = _evaluate(
            validation_rows,
            fixture_root,
            model,
            score_threshold,
        )
        test_metrics = _evaluate(
            test_rows,
            fixture_root,
            model,
            score_threshold,
        )

        svm.save(str(output_directory / "model.yml"))
        (output_directory / "splits.json").write_text(
            (dataset_directory / "splits.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        metadata = {
            "modelType": "opencv_hog_linear_svm",
            "formatVersion": 1,
            "trainingSeed": seed,
            "patchSizePx": 64,
            "changeThreshold": 32,
            "scoreSign": score_sign,
            "scoreThreshold": score_threshold,
            "scoreIsProbability": False,
            "datasetSummary": dataset_summary,
            "trainingExampleCounts": training_example_counts,
            "validationMetrics": validation_metrics,
            "testMetrics": test_metrics,
            "limitations": [
                "Prototype trained on a small fixture collection.",
                "Targets in non-manually-clicked camera views are homography-derived.",
                "Flight hard negatives are available only for manually annotated views.",
                "No-dart fixtures contain no meaningful changed-region hard negatives.",
                "Scores are ranking margins, not calibrated confidence.",
            ],
        }
        (output_directory / "metadata.json").write_text(
            json.dumps(metadata, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )
    return metadata


def main() -> int:
    default_root = Path(__file__).resolve().parents[2] / "tests" / "fixtures"
    parser = ArgumentParser(
        description="Train and evaluate an offline OpenCV dart-tip prototype."
    )
    parser.add_argument("--fixture-root", type=Path, default=default_root)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    try:
        metadata = train_tip_model(args.fixture_root, args.output, args.seed)
    except (OSError, ValueError, json.JSONDecodeError, cv2.error) as error:
        parser.exit(1, f"Could not train dart-tip prototype: {error}\n")

    print(f"Trained model: {args.output / 'model.yml'}")
    print(f"Training examples: {metadata['trainingExampleCounts']}")
    print(f"Validation metrics: {metadata['validationMetrics']}")
    print(f"Test metrics: {metadata['testMetrics']}")
    print("SVM scores are ranking margins, not probabilities.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
