#!/usr/bin/env python3
"""Create a stage-two model package and model_manifest.json."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE_ROOT / "src"))

from remote_image.modules.damage.manifest import (  # noqa: E402
    InferenceOptions,
    ManifestError,
    ModelInputSpec,
    ObjectAggregationSpec,
)
from remote_image.modules.damage.packaging import PackageError, package_model  # noqa: E402


def _read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--class-map", type=Path, required=True)
    parser.add_argument("--object-aggregation", type=Path, required=True)
    parser.add_argument("--allowed-options", type=Path, required=True)
    parser.add_argument("--evaluation", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--model-name", required=True)
    parser.add_argument("--model-version", required=True)
    parser.add_argument(
        "--task",
        choices=("building_damage", "building_segmentation"),
        default="building_damage",
    )
    parser.add_argument("--default-tile-size", type=int, required=True)
    parser.add_argument("--default-overlap-ratio", type=float, required=True)
    parser.add_argument("--default-confidence-threshold", type=float, required=True)
    parser.add_argument("--default-device", default="cpu")
    parser.add_argument("--default-batch-size", type=int, default=1)
    parser.add_argument("--dependencies", type=Path)
    parser.add_argument("--training-config", type=Path)
    parser.add_argument("--data-manifest", type=Path)
    parser.add_argument("--weights-filename", default="model.pt")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="Mark the package confirmed; requires a confirmed input spec",
    )
    args = parser.parse_args()

    try:
        spec = ModelInputSpec.from_dict(_read_json(args.spec))
        aggregation = ObjectAggregationSpec.from_dict(
            _read_json(args.object_aggregation)
        )
        class_map = _read_json(args.class_map)
        allowed_options = _read_json(args.allowed_options)
        dependencies = _read_json(args.dependencies) if args.dependencies else {}
        training_config = _read_json(args.training_config) if args.training_config else {}
        data_manifest = _read_json(args.data_manifest) if args.data_manifest else {}
        manifest, manifest_path = package_model(
            weights_path=args.weights,
            spec=spec,
            class_map=class_map,
            evaluation_path=args.evaluation,
            output_dir=args.output_dir,
            model_name=args.model_name,
            model_version=args.model_version,
            task=args.task,
            default_options=InferenceOptions(
                tile_size_px=args.default_tile_size,
                overlap_ratio=args.default_overlap_ratio,
                confidence_threshold=args.default_confidence_threshold,
                device=args.default_device,
                batch_size=args.default_batch_size,
            ),
            allowed_options=allowed_options,
            object_aggregation=aggregation,
            dependencies=dependencies,
            training_config=training_config,
            data_manifest=data_manifest,
            weights_filename=args.weights_filename,
            overwrite=args.overwrite,
            status="confirmed" if args.confirm else "draft",
        )
    except (OSError, json.JSONDecodeError, ManifestError, PackageError) as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1

    print(
        f"WROTE {manifest_path} | "
        f"sha256={manifest.weights_sha256} status={manifest.status}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
