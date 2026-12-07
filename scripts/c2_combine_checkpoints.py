#!/usr/bin/env python3
"""Combine the C2 localizer and hierarchical classifier checkpoints."""

from __future__ import annotations

import argparse
from pathlib import Path

import torch


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--localizer", type=Path, required=True)
    parser.add_argument("--classifier", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    localizer = torch.load(
        args.localizer,
        map_location="cpu",
        weights_only=True,
    )
    classifier = torch.load(
        args.classifier,
        map_location="cpu",
        weights_only=True,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    torch.save(
        {
            "model_name": "damage-two-stage-hierarchical-r50",
            "model_version": "v1",
            "localizer_model_class": "DamageResNetUNetMultiTask",
            "classifier_model_class": "HierarchicalBuildingDamageClassifier",
            "localizer_state_dict": localizer["model_state_dict"],
            "classifier_state_dict": classifier["model_state_dict"],
            "localizer_epoch": localizer.get("epoch"),
            "classifier_epoch": classifier.get("epoch"),
        },
        args.output,
    )
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
