#!/usr/bin/env python3
"""Run C2 Stage 4 dataset checks and baseline-compatible evaluations."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE_ROOT / "src"))

from remote_image.core.contracts import DatasetManifest  # noqa: E402
from remote_image.core.serialization import from_payload, to_payload  # noqa: E402
from remote_image.modules.damage.dataset import (  # noqa: E402
    build_dataset,
    write_dataset_audit,
)
from remote_image.modules.damage.evaluation import (  # noqa: E402
    EvaluationInputError,
    read_class_map,
)
from remote_image.modules.damage.stage4 import (  # noqa: E402
    _EvaluationIdentity,
    _read_object_file,
    evaluate_end_to_end_groups,
    evaluate_footprint_predictions,
)


def _identity(args: argparse.Namespace) -> _EvaluationIdentity:
    return _EvaluationIdentity(
        model_name=args.model_name,
        model_version=args.model_version,
        dataset_name=args.dataset_name,
        dataset_version=args.dataset_version,
        split=args.split,
        seed=args.seed,
        split_strategy="scene_or_image_pair",
        spatial_overlap_checked=args.spatial_overlap_checked,
    )


def _build_dataset(args: argparse.Namespace) -> int:
    payload = json.loads(args.manifest.read_text(encoding="utf-8"))
    manifest = from_payload(DatasetManifest, payload)
    bundle = build_dataset(manifest)
    report_paths = write_dataset_audit(manifest, args.output_dir)
    bundle_path = args.output_dir / "dataset_bundle.json"
    bundle_path.write_text(
        json.dumps(to_payload(bundle), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"bundle={bundle_path}")
    print(f"audit={report_paths['audit']}")
    print(f"event_split={report_paths['event_split']}")
    return 0


def _evaluate_footprints(args: argparse.Namespace) -> int:
    labels = read_class_map(args.labels, id_column=args.id_column)
    predictions = read_class_map(
        args.predictions, id_column=args.id_column
    )
    report = evaluate_footprint_predictions(
        labels,
        predictions,
        identity=_identity(args),
        output_dir=args.output_dir,
    )
    print(f"evaluation={report.artifacts['evaluation']}")
    print(f"status={report.status}")
    print(f"macro_f1_damage4={report.metrics.get('macro_f1_damage4')}")
    return 0


def _evaluate_end_to_end(args: argparse.Namespace) -> int:
    truth = _read_object_file(args.labels, "direct")
    predictions = _read_object_file(args.predictions, "direct")
    report = evaluate_end_to_end_groups(
        {"direct": truth},
        {"direct": predictions},
        identity=_identity(args),
        output_dir=args.output_dir,
        iou_threshold=args.iou_threshold,
    )
    print(f"evaluation={report.artifacts['evaluation']}")
    print(f"matches={report.artifacts['matches']}")
    print(f"misses={report.artifacts['misses']}")
    print(f"status={report.status}")
    return 0


def _common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--model-name", default="unknown-model")
    parser.add_argument("--model-version", default="unfrozen")
    parser.add_argument("--dataset-name", default="unspecified-dataset")
    parser.add_argument("--dataset-version", default="unfrozen")
    parser.add_argument("--split", choices=("train", "val", "test"), default="test")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--spatial-overlap-checked", action="store_true")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    dataset_parser = subparsers.add_parser("build-dataset")
    dataset_parser.add_argument("--manifest", type=Path, required=True)
    dataset_parser.add_argument("--output-dir", type=Path, required=True)
    dataset_parser.set_defaults(handler=_build_dataset)

    footprints = subparsers.add_parser("evaluate-footprints")
    _common(footprints)
    footprints.add_argument("--labels", type=Path, required=True)
    footprints.add_argument("--predictions", type=Path, required=True)
    footprints.add_argument("--id-column", default="building_id")
    footprints.add_argument("--output-dir", type=Path, required=True)
    footprints.set_defaults(handler=_evaluate_footprints)

    end_to_end = subparsers.add_parser("evaluate-end-to-end")
    _common(end_to_end)
    end_to_end.add_argument("--labels", type=Path, required=True)
    end_to_end.add_argument("--predictions", type=Path, required=True)
    end_to_end.add_argument("--iou-threshold", type=float, default=0.5)
    end_to_end.add_argument("--output-dir", type=Path, required=True)
    end_to_end.set_defaults(handler=_evaluate_end_to_end)

    args = parser.parse_args()
    try:
        return int(args.handler(args))
    except (OSError, ValueError, KeyError) as exc:
        print(f"FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
