#!/usr/bin/env python3
"""Prepare a provisional Stage 4 manifest and building labels from local xBD masks.

This is a local pretraining aid only. Connected components of a class mask can
merge adjacent buildings of the same class, so these polygons are not R2
independent annotations and cannot be used for final acceptance claims.
"""

from __future__ import annotations

import argparse
from collections import Counter
import csv
import json
from pathlib import Path
import sys

import numpy as np
from PIL import Image


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from remote_image.core.contracts import (  # noqa: E402
    DatasetItem,
    DatasetManifest,
)
from remote_image.core.serialization import to_payload  # noqa: E402
from remote_image.modules.damage.dataset import (  # noqa: E402
    build_dataset,
    write_dataset_audit,
)


MASK_CLASSES = {
    1: "no-damage",
    2: "minor-damage",
    3: "major-damage",
    4: "destroyed",
}


def _contour_wkt(component_mask: np.ndarray, minimum_area: int) -> str | None:
    try:
        import cv2
    except ImportError as exc:
        raise RuntimeError("OpenCV (opencv-python) is required for provisional mask parsing") from exc
    contours, _ = cv2.findContours(
        component_mask.astype(np.uint8),
        cv2.RETR_EXTERNAL,
        cv2.CHAIN_APPROX_SIMPLE,
    )
    if not contours:
        return None
    contour = max(contours, key=cv2.contourArea)
    if cv2.contourArea(contour) < minimum_area:
        return None
    contour = cv2.approxPolyDP(contour, 0.5, True).reshape(-1, 2)
    if len(contour) < 3:
        return None
    points = [(float(x), float(y)) for x, y in contour]
    points.append(points[0])
    return "POLYGON ((" + ", ".join(f"{x:.2f} {y:.2f}" for x, y in points) + "))"


def _mask_components(mask: np.ndarray, minimum_area: int):
    try:
        import cv2
    except ImportError as exc:
        raise RuntimeError("OpenCV (opencv-python) is required for provisional mask parsing") from exc
    for value, damage_class in MASK_CLASSES.items():
        selected = (mask == value).astype(np.uint8)
        count, labels, stats, _ = cv2.connectedComponentsWithStats(
            selected,
            connectivity=8,
        )
        for component_id in range(1, count):
            area = int(stats[component_id, cv2.CC_STAT_AREA])
            if area < minimum_area:
                continue
            component_mask = labels == component_id
            wkt = _contour_wkt(component_mask, minimum_area)
            if wkt is not None:
                yield damage_class, wkt


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--manifest-dir",
        type=Path,
        default=Path(r"D:\tiaozhanbei\Remote-image-C2\data_manifests"),
    )
    parser.add_argument(
        "--data-root",
        type=Path,
        default=Path(r"D:\tiaozhanbei\data"),
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=PROJECT_ROOT / "outputs" / "c2_provisional" / "xbd",
    )
    parser.add_argument("--minimum-component-area", type=int, default=8)
    args = parser.parse_args()

    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    labels_path = output_dir / "provisional_building_labels.csv"
    label_fields = [
        "image_id",
        "event",
        "split",
        "building_id",
        "damage_class",
        "wkt",
        "source_note",
    ]
    items: list[DatasetItem] = []
    counts: dict[str, Counter[str]] = {
        "train": Counter(),
        "val": Counter(),
        "test": Counter(),
    }
    with labels_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=label_fields)
        writer.writeheader()
        for split in ("train", "val", "test"):
            manifest_path = args.manifest_dir / f"{split}.csv"
            with manifest_path.open("r", encoding="utf-8-sig", newline="") as source:
                rows = list(csv.DictReader(source))
            for row in rows:
                image_id = row["image_id"].strip()
                event = row["event"].strip()
                pre_path = (args.data_root / row["pre_image"]).resolve()
                post_path = (args.data_root / row["post_image"]).resolve()
                mask_path = (args.data_root / row["mask"]).resolve()
                for path in (pre_path, post_path, mask_path):
                    if not path.is_file():
                        raise FileNotFoundError(path)
                mask = np.asarray(Image.open(mask_path).convert("L"), dtype=np.uint8)
                building_index = 0
                for damage_class, wkt in _mask_components(
                    mask, args.minimum_component_area
                ):
                    building_index += 1
                    counts[split][damage_class] += 1
                    writer.writerow(
                        {
                            "image_id": image_id,
                            "event": event,
                            "split": split,
                            "building_id": f"{image_id}_b{building_index:04d}",
                            "damage_class": damage_class,
                            "wkt": wkt,
                            "source_note": (
                                "provisional connected component from xBD PNG mask; "
                                "not R2 independent annotation"
                            ),
                        }
                    )
                items.append(
                    DatasetItem(
                        sample_id=image_id,
                        event_id=event,
                        scene_id=image_id,
                        image_pair_id=image_id,
                        group_id=event,
                        split=split,  # type: ignore[arg-type]
                        pre_event_path=pre_path,
                        post_event_path=post_path,
                        label_path=labels_path,
                        footprint_path=None,
                        source="xBD local PNG mask",
                        license_id="xBD Challenge research-use terms; verify before redistribution",
                    )
                )

    manifest = DatasetManifest(
        dataset_name="xBD",
        dataset_version="local-mask-split-provisional-2026-12-28",
        items=tuple(items),
        source_url="https://xview2.org/dataset",
        license_id="xBD Challenge research-use terms; verify before redistribution",
        split_strategy="scene_or_image_pair",
        spatial_overlap_checked=False,
        overlap_report_path=None,
    )
    bundle = build_dataset(manifest)
    write_dataset_audit(manifest, output_dir)
    manifest_path = output_dir / "dataset_manifest.json"
    manifest_path.write_text(
        json.dumps(to_payload(manifest), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    summary = {
        "status": "provisional",
        "warning": (
            "Building polygons are connected components of local xBD masks, "
            "not R2 frozen independent annotations; results cannot be used for final signoff."
        ),
        "images": {name: len(bundle.splits[name].items) for name in ("train", "val", "test")},
        "buildings": {name: sum(value.values()) for name, value in counts.items()},
        "classes": {name: dict(sorted(value.items())) for name, value in counts.items()},
        "manifest": str(manifest_path),
        "labels": str(labels_path),
    }
    (output_dir / "provisional_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
