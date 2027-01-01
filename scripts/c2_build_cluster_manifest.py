#!/usr/bin/env python3
"""Build a Stage 4 DatasetManifest on a remote training host.

The old xBD manifests use columns image_id/event/pre_image/post_image/mask;
the existing recovered label table uses
image_id/building_id/damage_class/wkt. This adapter joins their metadata without
copying the images or label table into Git.
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import sys


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from remote_image.core.contracts import DatasetItem, DatasetManifest  # noqa: E402
from remote_image.core.serialization import to_payload  # noqa: E402
from remote_image.modules.damage.dataset import (  # noqa: E402
    build_dataset,
    write_dataset_audit,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-manifest-dir", type=Path, required=True)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--building-labels", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--dataset-version", default="xbd-event-split-stage4")
    parser.add_argument("--spatial-overlap-checked", action="store_true")
    parser.add_argument("--overlap-report", type=Path)
    args = parser.parse_args()

    labels_path = args.building_labels.resolve()
    if not labels_path.is_file():
        raise SystemExit(f"building labels do not exist: {labels_path}")
    with labels_path.open("r", encoding="utf-8-sig", newline="") as handle:
        fields = set(csv.DictReader(handle).fieldnames or [])
    required = {"image_id", "building_id", "damage_class", "wkt"}
    if not required <= fields:
        raise SystemExit(
            f"{labels_path}: missing required columns {sorted(required - fields)}"
        )

    items: list[DatasetItem] = []
    split_counts: dict[str, int] = {}
    for split in ("train", "val", "test"):
        manifest_path = args.source_manifest_dir / f"{split}.csv"
        if not manifest_path.is_file():
            raise SystemExit(f"source manifest does not exist: {manifest_path}")
        with manifest_path.open("r", encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        split_counts[split] = len(rows)
        for row in rows:
            image_id = row["image_id"].strip()
            event = row["event"].strip()
            pre_path = (args.data_root / row["pre_image"]).resolve()
            post_path = (args.data_root / row["post_image"]).resolve()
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
                    source="xBD recovered building labels",
                    license_id="xBD Challenge research-use terms; verify before redistribution",
                )
            )

    manifest = DatasetManifest(
        dataset_name="xBD",
        dataset_version=args.dataset_version,
        items=tuple(items),
        source_url="https://xview2.org/dataset",
        license_id="xBD Challenge research-use terms; verify before redistribution",
        split_strategy="scene_or_image_pair",
        spatial_overlap_checked=args.spatial_overlap_checked,
        overlap_report_path=(
            args.overlap_report.resolve() if args.overlap_report else None
        ),
    )
    bundle = build_dataset(manifest)
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    write_dataset_audit(manifest, output_dir)
    manifest_path = output_dir / "dataset_manifest.json"
    manifest_path.write_text(
        json.dumps(to_payload(manifest), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    summary = {
        "manifest": str(manifest_path),
        "images": {
            name: len(bundle.splits[name].items)
            for name in ("train", "val", "test")
        },
        "building_labels": str(labels_path),
        "spatial_overlap_checked": manifest.spatial_overlap_checked,
        "events": {
            name: sorted(
                {
                    item.event_id
                    for item in bundle.splits[name].items
                }
            )
            for name in ("train", "val", "test")
        },
    }
    (output_dir / "cluster_manifest_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
