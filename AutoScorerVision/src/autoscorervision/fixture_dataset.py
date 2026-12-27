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
    camera_views: Counter[int] = field(default_factory=Counter)
    visible_camera_views: Counter[int] = field(default_factory=Counter)
    occluded_camera_views: Counter[int] = field(default_factory=Counter)
    unreviewed_camera_views: Counter[int] = field(default_factory=Counter)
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
            if not isinstance(target, dict) or not all(
                isinstance(target.get(axis), (int, float))
                and not isinstance(target.get(axis), bool)
                and math.isfinite(target[axis])
                for axis in ("x", "y")
            ):
                report.issues.append(f"{manifest_path}: dart has no numeric board-coordinate label")
            labeled_camera_id = dart.get("labeledCameraId")
            if dart.get("labelSource") != "manual_board" and (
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
        result["negative_camera_views"] = dict(report.negative_camera_views)
        print(json.dumps(result, indent=2))
    else:
        print(f"Guided fixtures: {report.fixture_count}")
        print(f"Labeled dart throws: {report.dart_count}")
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
