#!/usr/bin/env python3
"""Evaluate building-level damage predictions against an independent split."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE_ROOT / "src"))

from remote_image.modules.damage.evaluation import (  # noqa: E402
    EvaluationInputError,
    evaluate_classification,
    read_class_map,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--labels", type=Path, required=True)
    parser.add_argument("--predictions", type=Path, required=True)
    parser.add_argument("--event-id", required=True)
    parser.add_argument("--id-column", default="building_id")
    parser.add_argument("--class-column", default="damage_class")
    parser.add_argument("--model-name")
    parser.add_argument("--model-version")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    try:
        labels = read_class_map(
            args.labels,
            id_column=args.id_column,
            class_column=args.class_column,
        )
        predictions = read_class_map(
            args.predictions,
            id_column=args.id_column,
            class_column=args.class_column,
        )
        report = evaluate_classification(
            labels,
            predictions,
            event_id=args.event_id,
            model_name=args.model_name,
            model_version=args.model_version,
        )
    except (OSError, EvaluationInputError) as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        f"WROTE {args.output} | n={report['sample_count']} "
        f"accuracy={report['overall']['accuracy']:.4f} "
        f"macro_f1_damage4={report['overall']['macro_f1_damage4']:.4f}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
