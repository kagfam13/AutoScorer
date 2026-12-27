from argparse import ArgumentParser
import json
import os
from pathlib import Path
import sys
import tempfile

import cv2
import numpy as np

from autoscorervision.fixture_dataset import inspect_fixture_dataset


def pending_visibility_views(fixture_root: Path) -> list[dict[str, object]]:
    audit = inspect_fixture_dataset(fixture_root)
    if audit.issues:
        raise ValueError("Fixture audit failed:\n" + "\n".join(audit.issues))

    pending = []
    for manifest_path in sorted(fixture_root.glob("*/manifest.json")):
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("formatVersion") != 2:
            continue
        cameras = {
            camera["cameraId"]: camera
            for camera in manifest["cameras"]
        }
        for dart in manifest["darts"]:
            for view in dart["views"]:
                if "tipVisible" in view:
                    continue
                camera_id = view["cameraId"]
                pending.append(
                    {
                        "manifestPath": manifest_path,
                        "fixtureName": manifest_path.parent.name,
                        "dartIndex": dart["dartIndex"],
                        "cameraId": camera_id,
                        "afterImage": manifest_path.parent / view["afterImage"],
                        "targetBoardMm": dart["targetBoardMm"],
                        "camera": cameras[camera_id],
                    }
                )
    return pending


def _write_json_atomically(path: Path, payload: dict[str, object]) -> None:
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}-",
            suffix=".tmp",
            delete=False,
        ) as file:
            temporary_path = Path(file.name)
            json.dump(payload, file, indent=2)
            file.write("\n")
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def save_visibility(
    manifest_path: Path,
    dart_index: int,
    camera_id: int,
    tip_visible: bool,
) -> None:
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        dart = next(dart for dart in manifest["darts"] if dart["dartIndex"] == dart_index)
        view = next(view for view in dart["views"] if view["cameraId"] == camera_id)
    except (OSError, json.JSONDecodeError, KeyError, StopIteration, TypeError) as error:
        raise ValueError(f"Could not locate dart {dart_index}, camera {camera_id}") from error
    view["tipVisible"] = tip_visible

    label_path = manifest_path.parent / f"dart-{dart_index:02d}" / "label.json"
    if label_path.is_file():
        try:
            label = json.loads(label_path.read_text(encoding="utf-8"))
            label_view = next(
                view
                for view in label["views"]
                if view["cameraId"] == camera_id
            )
        except (OSError, json.JSONDecodeError, KeyError, StopIteration, TypeError) as error:
            raise ValueError(f"Could not update dart label file: {label_path}") from error
        label_view["tipVisible"] = tip_visible
        _write_json_atomically(label_path, label)
    _write_json_atomically(manifest_path, manifest)


def _project_target(
    target: dict[str, float],
    camera: dict[str, object],
) -> tuple[int, int] | None:
    try:
        inverse = np.linalg.inv(np.asarray(camera["homography"], dtype=np.float64))
        projected = inverse @ np.array([target["x"], target["y"], 1.0])
    except (KeyError, np.linalg.LinAlgError, TypeError, ValueError):
        return None
    if not np.isfinite(projected).all() or abs(projected[2]) < 1e-10:
        return None
    x = float(projected[0] / projected[2])
    y = float(projected[1] / projected[2])
    if not 0 <= x < camera["imageWidth"] or not 0 <= y < camera["imageHeight"]:
        return None
    return round(x), round(y)


def review_visibility(fixture_root: Path) -> int:
    pending = pending_visibility_views(fixture_root)
    if not pending:
        print("All recorded dart views already have visibility labels.")
        return 0

    print(f"Reviewing {len(pending)} camera views.")
    print("Keys: V = visible, O = occluded/unclear, S = skip, Q = quit.")
    window_name = "AutoScorer fixture visibility review"
    cv2.namedWindow(window_name, cv2.WINDOW_NORMAL)
    try:
        for index, item in enumerate(pending, start=1):
            image = cv2.imread(str(item["afterImage"]))
            if image is None:
                raise OSError(f"Could not read review image: {item['afterImage']}")

            camera = item["camera"]
            target = item["targetBoardMm"]
            image_point = _project_target(target, camera)
            if image_point is not None:
                cv2.drawMarker(
                    image,
                    image_point,
                    (0, 0, 255),
                    cv2.MARKER_CROSS,
                    28,
                    2,
                )
            header = (
                f"{index}/{len(pending)} {item['fixtureName']} "
                f"dart {item['dartIndex']} camera {item['cameraId']} "
                f"target=({target['x']:.1f}, {target['y']:.1f}) mm"
            )
            cv2.putText(
                image,
                header,
                (15, 30),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.65,
                (0, 255, 255),
                2,
                cv2.LINE_AA,
            )
            cv2.imshow(window_name, image)
            while True:
                key = cv2.waitKey(0) & 0xFF
                try:
                    choice = chr(key).lower()
                except ValueError:
                    choice = ""
                if choice == "q":
                    return 0
                if choice == "s":
                    break
                if choice not in ("v", "o"):
                    print("Use V, O, S, or Q.")
                    continue
                save_visibility(
                    item["manifestPath"],
                    item["dartIndex"],
                    item["cameraId"],
                    tip_visible=choice == "v",
                )
                break
    finally:
        cv2.destroyWindow(window_name)
    return 0


def main() -> int:
    default_root = Path(__file__).resolve().parents[2] / "tests" / "fixtures"
    parser = ArgumentParser(
        description="Review visibility labels for saved dart-camera views."
    )
    parser.add_argument("fixture_root", nargs="?", type=Path, default=default_root)
    args = parser.parse_args()
    try:
        return review_visibility(args.fixture_root)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        parser.exit(1, f"Could not review fixture visibility: {error}\n")


if __name__ == "__main__":
    sys.exit(main())
