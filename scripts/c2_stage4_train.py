#!/usr/bin/env python3
"""Run one isolated C2 Stage 4 hierarchical-classifier experiment."""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from remote_image.core.contracts import (  # noqa: E402
    DatasetManifest,
    TrainingConfig,
)
from remote_image.core.serialization import from_payload  # noqa: E402
from remote_image.modules.damage.dataset import build_dataset  # noqa: E402
from remote_image.modules.damage.training import (  # noqa: E402
    STRATEGIES,
    TrainingRunOptions,
    _dataset_records,
    train_hierarchical_model,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-manifest", type=Path, required=True)
    parser.add_argument("--strategy", choices=STRATEGIES, default="baseline")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--base-checkpoint", type=Path)
    parser.add_argument("--model-name", default="damage-stage4-hierarchical-r50")
    parser.add_argument("--model-version")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--epochs", type=int, default=1)
    parser.add_argument("--batch-size", type=int, default=2)
    parser.add_argument("--learning-rate", type=float, default=0.00008)
    parser.add_argument("--device", default="auto")
    parser.add_argument("--crop-size", type=int, default=128)
    parser.add_argument("--context-ratio", type=float, default=0.30)
    parser.add_argument("--amp", action="store_true")
    parser.add_argument("--max-steps", type=int)
    parser.add_argument(
        "--check-data-only",
        action="store_true",
        help="Parse labels and report counts without importing PyTorch.",
    )
    args = parser.parse_args()

    try:
        payload = json.loads(args.dataset_manifest.read_text(encoding="utf-8"))
        manifest = from_payload(DatasetManifest, payload)
        bundle = build_dataset(manifest)
        train_records, train_excluded = _dataset_records(bundle.splits["train"])
        val_records, val_excluded = _dataset_records(bundle.splits["val"])
        if args.check_data_only:
            print(
                json.dumps(
                    {
                        "train_buildings": len(train_records),
                        "validation_buildings": len(val_records),
                        "excluded_unclassified": {
                            "train": train_excluded,
                            "validation": val_excluded,
                        },
                        "train_classes": dict(
                            sorted(Counter(r.damage_class for r in train_records).items())
                        ),
                        "validation_classes": dict(
                            sorted(Counter(r.damage_class for r in val_records).items())
                        ),
                        "train_events": sorted(
                            {r.event_id for r in train_records}
                        ),
                        "validation_events": sorted(
                            {r.event_id for r in val_records}
                        ),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0

        config = TrainingConfig(
            seed=args.seed,
            epochs=args.epochs,
            batch_size=args.batch_size,
            learning_rate=args.learning_rate,
            device=args.device,
        )
        options = TrainingRunOptions(
            strategy=args.strategy,
            output_dir=args.output_dir,
            model_name=args.model_name,
            model_version=args.model_version,
            base_checkpoint=args.base_checkpoint,
            crop_size=args.crop_size,
            context_ratio=args.context_ratio,
            amp=args.amp,
            max_steps=args.max_steps,
        )
        artifact, report = train_hierarchical_model(
            bundle, config, options=options
        )
        print(
            json.dumps(
                {
                    "artifact": {
                        "model_name": artifact.model_name,
                        "model_version": artifact.model_version,
                        "weights_path": str(artifact.weights_path),
                        "weights_sha256": artifact.weights_sha256,
                    },
                    "report": str(Path(args.output_dir) / "training_report.json"),
                    "best_macro_f1_damage4": report["best_macro_f1_damage4"],
                    "status": report["status"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(f"FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
