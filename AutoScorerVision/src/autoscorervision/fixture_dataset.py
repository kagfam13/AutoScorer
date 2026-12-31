from argparse import ArgumentParser
from collections import Counter
from dataclasses import asdict, dataclass, field
import json
import math
from pathlib import Path
import sys

import cv2


@dataclass
class FixtureDatasetReport:
    fixture_count: int = 0
    dart_count: int = 0
    miss_dart_count: int = 0
    camera_views: Counter[int] = field(default_factory=Counter)
    visible_camera_views: Counter[int] = field(default_factory=Counter)
    occluded_camera_views: Counter[int] = field(default_factory=Counter)
    unreviewed_camera_views: Counter[int] = field(default_factory=Counter)
    flight_negative_camera_views: Counter[int] = field(default_factory=Counter)
    negative_transition_count: int = 0
    negative_camera_views: Counter[int] = field(default_factory=Counter)
    legacy_fixture_count: int = 0
    image_bytes: int = 0
    issues: list[str] = field(default_factory=list)


def inspect_fixture_dataset(root: Path) -> FixtureDatasetReport:
    report = FixtureDatasetReport()
    if not root.is_dir():
        report.issues.append(f"Fixture directory does not exist: {root}")
        return report

    manifests = sorted(root.glob("*/manifest.json"))
    for manifest_path in manifests:
        fixture_dir = manifest_path.parent
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            report.issues.append(f"{manifest_path}: cannot read manifest: {error}")
            continue

        if not isinstance(manifest, dict):
            report.issues.append(f"{manifest_path}: manifest must be an object")
            continue
        if manifest.get("formatVersion") != 2:
            report.legacy_fixture_count += 1
            continue

        report.fixture_count += 1
        cameras = manifest.get("cameras")
        camera_data: dict[int, dict[str, object]] = {}
        if not isinstance(cameras, list):
            report.issues.append(f"{manifest_path}: cameras must be a list")
            cameras = []
        camera_ids = set()
        for camera in cameras:
            if not isinstance(camera, dict):
                report.issues.append(f"{manifest_path}: camera entry must be an object")
                continue
            camera_id = camera.get("cameraId")
            if not isinstance(camera_id, int) or isinstance(camera_id, bool):
                report.issues.append(f"{manifest_path}: camera ID must be an integer")
                continue
            camera_ids.add(camera_id)
            camera_data[camera_id] = camera

        empty_images = manifest.get("emptyBoardImages")
        if not isinstance(empty_images, dict):
            report.issues.append(f"{manifest_path}: emptyBoardImages must be an object")
        else:
            for relative_path in empty_images.values():
                _check_image(fixture_dir, relative_path, manifest_path, report)

        darts = manifest.get("darts")
        if not isinstance(darts, list):
            report.issues.append(f"{manifest_path}: darts must be a list")
            continue
        for dart in darts:
            report.dart_count += 1
            if not isinstance(dart, dict):
                report.issues.append(f"{manifest_path}: dart entry must be an object")
                continue
            target = dart.get("targetBoardMm")
            valid_target = isinstance(target, dict) and all(
                isinstance(target.get(axis), (int, float))
                and not isinstance(target.get(axis), bool)
                and math.isfinite(target[axis])
                for axis in ("x", "y")
            )
            if not valid_target:
                report.issues.append(f"{manifest_path}: dart has no numeric board-coordinate label")
            is_miss = dart.get("isMiss")
            if is_miss is not None and type(is_miss) is not bool:
                report.issues.append(f"{manifest_path}: isMiss must be true or false")
            derived_miss = (
                valid_target and math.hypot(target["x"], target["y"]) > 170
            )
            if (
                valid_target
                and type(is_miss) is bool
                and is_miss != derived_miss
            ):
                report.issues.append(
                    f"{manifest_path}: isMiss does not match the board coordinate"
                )
            if is_miss is True or (is_miss is None and derived_miss):
                report.miss_dart_count += 1
            labeled_camera_id = dart.get("labeledCameraId")
            label_source = dart.get("labelSource")
            if label_source not in (None, "manual_board", "model_confirmed", "camera_projection"):
                report.issues.append(f"{manifest_path}: unsupported dart label source")
            if label_source in (None, "camera_projection") and (
                not isinstance(labeled_camera_id, int)
                or isinstance(labeled_camera_id, bool)
                or labeled_camera_id not in camera_ids
            ):
                report.issues.append(f"{manifest_path}: dart's labeled camera is not calibrated")

            views = dart.get("views")
            if not isinstance(views, list):
                report.issues.append(f"{manifest_path}: dart views must be a list")
                continue
            for view in views:
                if not isinstance(view, dict):
                    report.issues.append(f"{manifest_path}: dart view must be an object")
                    continue
                camera_id = view.get("cameraId")
                if "tipVisible" in view and type(view["tipVisible"]) is not bool:
                    report.issues.append(
                        f"{manifest_path}: tipVisible must be true or false"
                    )
                if "flightVisible" in view:
                    flight_visible = view["flightVisible"]
                    if type(flight_visible) is not bool:
                        report.issues.append(
                            f"{manifest_path}: flightVisible must be true or false"
                        )
                    elif flight_visible:
                        if view.get("tipVisible") is not True:
                            report.issues.append(
                                f"{manifest_path}: flight annotation requires a visible dart tip"
                            )
                        point = view.get("flightImagePointPx")
                        region = view.get("flightImageRegionPx")
                        camera = camera_data.get(camera_id)
                        valid_point = (
                            point is not None
                            and _is_image_point(point, camera)
                        )
                        valid_region = (
                            region is not None
                            and _is_image_region(region, camera)
                        )
                        if point is not None and not valid_point:
                            report.issues.append(
                                f"{manifest_path}: flightImagePointPx must be inside its camera image"
                            )
                        if region is not None and not valid_region:
                            report.issues.append(
                                f"{manifest_path}: flightImageRegionPx must be inside its camera image"
                            )
                        if not valid_point and not valid_region:
                            report.issues.append(
                                f"{manifest_path}: visible flight requires an in-image point or region"
                            )
                        elif isinstance(camera_id, int) and not isinstance(camera_id, bool):
                            report.flight_negative_camera_views[camera_id] += 1
                        if valid_point and valid_region:
                            center_x = region["x"] + region["width"] / 2
                            center_y = region["y"] + region["height"] / 2
                            if (
                                abs(point["x"] - center_x) > 1
                                or abs(point["y"] - center_y) > 1
                            ):
                                report.issues.append(
                                    f"{manifest_path}: flight point must match the flight-region center"
                                )
                    elif "flightImagePointPx" in view:
                        report.issues.append(
                            f"{manifest_path}: flight point or region requires flightVisible true"
                        )
                    elif "flightImageRegionPx" in view:
                        report.issues.append(
                            f"{manifest_path}: flight point or region requires flightVisible true"
                        )
                elif "flightImagePointPx" in view or "flightImageRegionPx" in view:
                    report.issues.append(
                        f"{manifest_path}: flight point or region requires flightVisible true"
                    )
                if not isinstance(camera_id, int) or isinstance(camera_id, bool) or camera_id not in camera_ids:
                    report.issues.append(
                        f"{manifest_path}: view references uncalibrated camera {camera_id}"
                    )
                before = _check_image(
                    fixture_dir,
                    view.get("beforeImage"),
                    manifest_path,
                    report,
                )
                after = _check_image(
                    fixture_dir,
                    view.get("afterImage"),
                    manifest_path,
                    report,
                )
                if (
                    before is not None
                    and after is not None
                    and isinstance(camera_id, int)
                    and not isinstance(camera_id, bool)
                ):
                    report.camera_views[camera_id] += 1
                    visibility = view.get("tipVisible")
                    if visibility is True or (
                        visibility is None and camera_id == labeled_camera_id
                    ):
                        report.visible_camera_views[camera_id] += 1
                    elif visibility is False:
                        report.occluded_camera_views[camera_id] += 1
                    else:
                        report.unreviewed_camera_views[camera_id] += 1

        negatives = manifest.get("negativeTransitions", [])
        if not isinstance(negatives, list):
            report.issues.append(f"{manifest_path}: negativeTransitions must be a list")
            continue
        for negative in negatives:
            report.negative_transition_count += 1
            if not isinstance(negative, dict) or negative.get("label") != "no_new_dart":
                report.issues.append(f"{manifest_path}: invalid no-dart transition label")
                continue
            views = negative.get("views")
            if not isinstance(views, list):
                report.issues.append(f"{manifest_path}: no-dart views must be a list")
                continue
            for view in views:
                if not isinstance(view, dict):
                    report.issues.append(f"{manifest_path}: no-dart view must be an object")
                    continue
                camera_id = view.get("cameraId")
                if not isinstance(camera_id, int) or isinstance(camera_id, bool) or camera_id not in camera_ids:
                    report.issues.append(
                        f"{manifest_path}: no-dart view references uncalibrated camera {camera_id}"
                    )
                before = _check_image(
                    fixture_dir,
                    view.get("beforeImage"),
                    manifest_path,
                    report,
                )
                after = _check_image(
                    fixture_dir,
                    view.get("afterImage"),
                    manifest_path,
                    report,
                )
                if (
                    before is not None
                    and after is not None
                    and isinstance(camera_id, int)
                    and not isinstance(camera_id, bool)
                ):
                    report.negative_camera_views[camera_id] += 1

    return report


def _check_image(
    fixture_dir: Path,
    relative_path: object,
    manifest_path: Path,
    report: FixtureDatasetReport,
) -> Path | None:
    if not isinstance(relative_path, str):
        report.issues.append(f"{manifest_path}: image path must be a string")
        return None
    image_path = (fixture_dir / relative_path).resolve()
    try:
        image_path.relative_to(fixture_dir.resolve())
    except ValueError:
        report.issues.append(f"{manifest_path}: image path escapes fixture directory")
        return None
    if not image_path.is_file():
        report.issues.append(f"{manifest_path}: missing image {relative_path}")
        return None
    if cv2.imread(str(image_path), cv2.IMREAD_UNCHANGED) is None:
        report.issues.append(f"{manifest_path}: unreadable image {relative_path}")
        return None
    report.image_bytes += image_path.stat().st_size
    return image_path


def _is_image_point(point: object, camera: dict[str, object] | None) -> bool:
    if not isinstance(point, dict) or camera is None:
        return False
    x, y = point.get("x"), point.get("y")
    width, height = camera.get("imageWidth"), camera.get("imageHeight")
    return (
        isinstance(x, (int, float))
        and not isinstance(x, bool)
        and math.isfinite(x)
        and isinstance(y, (int, float))
        and not isinstance(y, bool)
        and math.isfinite(y)
        and isinstance(width, int)
        and width > 0
        and isinstance(height, int)
        and height > 0
        and 0 <= x < width
        and 0 <= y < height
    )


def _is_image_region(region: object, camera: dict[str, object] | None) -> bool:
    if not isinstance(region, dict) or camera is None:
        return False
    x, y = region.get("x"), region.get("y")
    width, height = region.get("width"), region.get("height")
    image_width, image_height = camera.get("imageWidth"), camera.get("imageHeight")
    return (
        all(
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            for value in (x, y, width, height)
        )
        and isinstance(image_width, int)
        and image_width > 0
        and isinstance(image_height, int)
        and image_height > 0
        and width > 0
        and height > 0
        and 0 <= x < image_width
        and 0 <= y < image_height
        and x + width <= image_width
        and y + height <= image_height
    )


def main() -> int:
    default_root = Path(__file__).resolve().parents[2] / "tests" / "fixtures"
    parser = ArgumentParser(description="Summarize and validate recorded dart fixtures.")
    parser.add_argument("fixture_root", nargs="?", type=Path, default=default_root)
    parser.add_argument("--json", action="store_true", help="print a JSON report")
    args = parser.parse_args()

    report = inspect_fixture_dataset(args.fixture_root)
    if args.json:
        result = asdict(report)
        result["camera_views"] = dict(report.camera_views)
        result["visible_camera_views"] = dict(report.visible_camera_views)
        result["occluded_camera_views"] = dict(report.occluded_camera_views)
        result["unreviewed_camera_views"] = dict(report.unreviewed_camera_views)
        result["flight_negative_camera_views"] = dict(
            report.flight_negative_camera_views
        )
        result["negative_camera_views"] = dict(report.negative_camera_views)
        print(json.dumps(result, indent=2))
    else:
        print(f"Guided fixtures: {report.fixture_count}")
        print(f"Labeled dart throws: {report.dart_count}")
        print(f"Missed darts: {report.miss_dart_count}")
        views = ", ".join(
            f"camera {camera_id}: {count}"
            for camera_id, count in sorted(report.camera_views.items())
        ) or "none"
        print(f"Complete before/after views: {views}")
        visible = ", ".join(
            f"camera {camera_id}: {count}"
            for camera_id, count in sorted(report.visible_camera_views.items())
        ) or "none"
        occluded = ", ".join(
            f"camera {camera_id}: {count}"
            for camera_id, count in sorted(report.occluded_camera_views.items())
        ) or "none"
        unreviewed = ", ".join(
            f"camera {camera_id}: {count}"
            for camera_id, count in sorted(report.unreviewed_camera_views.items())
        ) or "none"
        print(f"Tips visible: {visible}")
        print(f"Tips occluded/unclear: {occluded}")
        print(f"Visibility unreviewed: {unreviewed}")
        flight_views = ", ".join(
            f"camera {camera_id}: {count}"
            for camera_id, count in sorted(
                report.flight_negative_camera_views.items()
            )
        ) or "none"
        print(f"Flight hard-negative labels: {flight_views}")
        negative_views = ", ".join(
            f"camera {camera_id}: {count}"
            for camera_id, count in sorted(report.negative_camera_views.items())
        ) or "none"
        print(f"No-dart transitions: {report.negative_transition_count} ({negative_views})")
        print(f"Image data: {report.image_bytes / (1024 * 1024):.1f} MiB")
        print(f"Legacy fixtures skipped: {report.legacy_fixture_count}")
        if report.issues:
            print(f"Dataset issues: {len(report.issues)}")
            for issue in report.issues:
                print(f"  - {issue}")
        else:
            print("Dataset issues: none")
    return 1 if report.issues else 0


if __name__ == "__main__":
    sys.exit(main())
