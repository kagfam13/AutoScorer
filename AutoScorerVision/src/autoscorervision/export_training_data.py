from argparse import ArgumentParser
from collections import Counter
import json
import math
from pathlib import Path, PurePosixPath
import random
import sys

import numpy as np

from autoscorervision.fixture_dataset import inspect_fixture_dataset


def _session_splits(session_names: list[str], seed: int) -> dict[str, list[str]]:
    shuffled = sorted(session_names)
    random.Random(seed).shuffle(shuffled)
    if len(shuffled) < 3:
        return {"train": shuffled, "validation": [], "test": []}

    validation_count = max(1, round(len(shuffled) * 0.15))
    test_count = max(1, round(len(shuffled) * 0.15))
    while validation_count + test_count >= len(shuffled):
        if validation_count >= test_count:
            validation_count -= 1
        else:
            test_count -= 1

    return {
        "test": shuffled[:test_count],
        "validation": shuffled[test_count:test_count + validation_count],
        "train": shuffled[test_count + validation_count:],
    }


def _board_point_to_image(
    board_point: dict[str, float],
    camera: dict[str, object],
) -> dict[str, float]:
    homography = np.asarray(camera["homography"], dtype=np.float64)
    image_point = np.linalg.inv(homography) @ np.array(
        [board_point["x"], board_point["y"], 1.0],
        dtype=np.float64,
    )
    if not np.isfinite(image_point).all() or abs(image_point[2]) < 1e-10:
        raise ValueError("Board point cannot be projected into the camera image")
    x = float(image_point[0] / image_point[2])
    y = float(image_point[1] / image_point[2])
    if not 0 <= x < camera["imageWidth"] or not 0 <= y < camera["imageHeight"]:
        raise ValueError("Projected board point falls outside the camera image")
    return {"x": x, "y": y}


def _is_image_point(point: object, camera: dict[str, object]) -> bool:
    if not isinstance(point, dict):
        return False
    x, y = point.get("x"), point.get("y")
    return (
        isinstance(x, (int, float))
        and not isinstance(x, bool)
        and math.isfinite(x)
        and isinstance(y, (int, float))
        and not isinstance(y, bool)
        and math.isfinite(y)
        and 0 <= x < camera["imageWidth"]
        and 0 <= y < camera["imageHeight"]
    )


def _relative_image_path(fixture_name: str, fixture_path: str) -> str:
    return str(PurePosixPath(fixture_name) / PurePosixPath(fixture_path.replace("\\", "/")))


def export_training_data(
    fixture_root: Path,
    output_directory: Path,
    seed: int = 42,
) -> dict[str, object]:
    fixture_root = fixture_root.resolve()
    output_directory = output_directory.resolve()
    if output_directory == fixture_root or fixture_root in output_directory.parents:
        raise ValueError("Output directory must be outside the fixture directory")

    audit = inspect_fixture_dataset(fixture_root)
    if audit.issues:
        raise ValueError("Fixture audit failed:\n" + "\n".join(audit.issues))

    manifests = sorted(
        path
        for path in fixture_root.glob("*/manifest.json")
        if json.loads(path.read_text(encoding="utf-8")).get("formatVersion") == 2
    )
    samples_by_session: dict[str, list[dict[str, object]]] = {}
    skipped_occluded = 0
    skipped_unreviewed = 0
    skipped_projection = 0

    for manifest_path in manifests:
        fixture_dir = manifest_path.parent
        fixture_name = fixture_dir.name
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        camera_data = {
            camera["cameraId"]: camera
            for camera in manifest["cameras"]
        }
        samples: list[dict[str, object]] = []

        for dart in manifest["darts"]:
            target = dart["targetBoardMm"]
            label_source = dart.get("labelSource", "camera_projection")
            is_miss = dart.get(
                "isMiss",
                math.hypot(target["x"], target["y"]) > 170,
            )
            manually_labeled_camera = dart.get("labeledCameraId")
            for view in dart["views"]:
                camera_id = view["cameraId"]
                camera = camera_data[camera_id]
                tip_visible = view.get("tipVisible")
                if tip_visible is False:
                    skipped_occluded += 1
                    continue
                if camera_id == manually_labeled_camera and isinstance(
                    dart.get("labeledImagePoint"),
                    dict,
                ):
                    target_image_point = dart["labeledImagePoint"]
                    if not _is_image_point(target_image_point, camera):
                        skipped_projection += 1
                        continue
                    target_source = "manual_image_click"
                elif tip_visible is True:
                    try:
                        target_image_point = _board_point_to_image(
                            target,
                            camera,
                        )
                    except (KeyError, np.linalg.LinAlgError, ValueError):
                        skipped_projection += 1
                        continue
                    target_source = (
                        "confirmed_model_board_estimate"
                        if label_source == "model_confirmed"
                        else "board_homography_inverse"
                    )
                else:
                    skipped_unreviewed += 1
                    continue

                samples.append(
                    {
                        "sampleId": f"{fixture_name}:dart-{dart['dartIndex']:02d}:camera-{camera_id}",
                        "fixture": fixture_name,
                        "eventType": "dart",
                        "label": "dart_tip",
                        "cameraId": camera_id,
                        "imageWidth": camera["imageWidth"],
                        "imageHeight": camera["imageHeight"],
                        "beforeImage": _relative_image_path(fixture_name, view["beforeImage"]),
                        "afterImage": _relative_image_path(fixture_name, view["afterImage"]),
                        "targetBoardMm": target,
                        "targetImagePointPx": target_image_point,
                        "targetSource": target_source,
                        "labelSource": label_source,
                        "flightImagePointPx": (
                            view.get("flightImagePointPx")
                            if view.get("flightVisible") is True
                            else None
                        ),
                        "flightImageRegionPx": (
                            view.get("flightImageRegionPx")
                            if view.get("flightVisible") is True
                            else None
                        ),
                        "isMiss": is_miss,
                    }
                )

        for transition in manifest.get("negativeTransitions", []):
            for view in transition["views"]:
                camera_id = view["cameraId"]
                samples.append(
                    {
                        "sampleId": (
                            f"{fixture_name}:negative-{transition['sampleIndex']:02d}:"
                            f"camera-{camera_id}"
                        ),
                        "fixture": fixture_name,
                        "eventType": "negative_transition",
                        "label": "no_new_dart",
                        "cameraId": camera_id,
                        "imageWidth": camera_data[camera_id]["imageWidth"],
                        "imageHeight": camera_data[camera_id]["imageHeight"],
                        "beforeImage": _relative_image_path(
                            fixture_name,
                            view["beforeImage"],
                        ),
                        "afterImage": _relative_image_path(
                            fixture_name,
                            view["afterImage"],
                        ),
                        "targetBoardMm": None,
                        "targetImagePointPx": None,
                        "changedRegionCount": len(view.get("changeRegions", [])),
                    }
                )

        if samples:
            samples_by_session[fixture_name] = samples

    splits = _session_splits(sorted(samples_by_session), seed)
    session_split = {
        session_name: split
        for split, names in splits.items()
        for session_name in names
    }
    split_samples = {
        split: [
            sample
            for session_name in names
            for sample in samples_by_session[session_name]
        ]
        for split, names in splits.items()
    }

    output_directory.mkdir(parents=True, exist_ok=True)
    for split, samples in split_samples.items():
        content = "".join(
            json.dumps(sample, separators=(",", ":"), allow_nan=False) + "\n"
            for sample in samples
        )
        (output_directory / f"{split}.jsonl").write_text(content, encoding="utf-8")
    (output_directory / "splits.json").write_text(
        json.dumps(
            {"seed": seed, "fixtureRoot": str(fixture_root), "sessions": splits},
            indent=2,
        ),
        encoding="utf-8",
    )

    split_counts = {
        split: dict(Counter(sample["label"] for sample in samples))
        for split, samples in split_samples.items()
    }
    summary = {
        "fixtureRoot": str(fixture_root),
        "outputDirectory": str(output_directory),
        "sessionCount": len(samples_by_session),
        "sessionSplit": session_split,
        "sampleCounts": split_counts,
        "positiveViewCount": sum(
            counts.get("dart_tip", 0)
            for counts in split_counts.values()
        ),
        "flightNegativeViewCount": sum(
            sample["flightImagePointPx"] is not None
            or sample["flightImageRegionPx"] is not None
            for samples in split_samples.values()
            for sample in samples
            if sample["eventType"] == "dart"
        ),
        "missDartCount": audit.miss_dart_count,
        "missViewCount": sum(
            sample["isMiss"]
            for samples in split_samples.values()
            for sample in samples
            if sample["eventType"] == "dart"
        ),
        "negativeViewCount": sum(
            counts.get("no_new_dart", 0)
            for counts in split_counts.values()
        ),
        "skippedOccludedViews": skipped_occluded,
        "skippedUnreviewedViews": skipped_unreviewed,
        "skippedProjectionViews": skipped_projection,
    }
    (output_directory / "summary.json").write_text(
        json.dumps(summary, indent=2),
        encoding="utf-8",
    )
    return summary


def main() -> int:
    default_root = Path(__file__).resolve().parents[2] / "tests" / "fixtures"
    parser = ArgumentParser(
        description="Export fixture image pairs and labels for model training."
    )
    parser.add_argument("--fixture-root", type=Path, default=default_root)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    try:
        summary = export_training_data(args.fixture_root, args.output, args.seed)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        parser.exit(1, f"Could not export training data: {error}\n")

    print(f"Sessions: {summary['sessionCount']}")
    print(f"Positive camera views: {summary['positiveViewCount']}")
    print(f"Flight hard-negative views: {summary['flightNegativeViewCount']}")
    print(f"Missed dart views: {summary['missViewCount']}")
    print(f"No-dart camera views: {summary['negativeViewCount']}")
    print(f"Skipped occluded views: {summary['skippedOccludedViews']}")
    print(f"Skipped unreviewed views: {summary['skippedUnreviewedViews']}")
    print(f"Skipped invalid projections: {summary['skippedProjectionViews']}")
    print(f"Exported files to {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
