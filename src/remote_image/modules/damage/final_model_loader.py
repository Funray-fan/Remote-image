"""Load the packaged two-stage C2 model."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import torch

from .models.building_damage_hierarchical import (
    HierarchicalBuildingDamageClassifier,
)
from .models.damage_resnet_unet_multitask import DamageResNetUNetMultiTask


class FinalModelLoadError(ValueError):
    """Raised when the combined C2 model package is invalid."""


@dataclass(frozen=True)
class FinalModelBundle:
    localizer: DamageResNetUNetMultiTask
    classifier: HierarchicalBuildingDamageClassifier
    model_name: str
    model_version: str


def _required_key(checkpoint: Mapping[str, Any], key: str) -> Any:
    if key not in checkpoint:
        raise FinalModelLoadError(f"model package is missing {key}")
    return checkpoint[key]


def load_final_model_bundle(
    weights_path: str | Path,
    device: str,
) -> FinalModelBundle:
    """Load both state dictionaries from one packaged checkpoint."""

    path = Path(weights_path)
    if not path.is_file():
        raise FinalModelLoadError(f"model package does not exist: {path}")
    checkpoint = torch.load(
        path,
        map_location="cpu",
        weights_only=True,
    )
    if not isinstance(checkpoint, Mapping):
        raise FinalModelLoadError("model package must contain a mapping")

    localizer_class = _required_key(checkpoint, "localizer_model_class")
    classifier_class = _required_key(checkpoint, "classifier_model_class")
    if localizer_class != "DamageResNetUNetMultiTask":
        raise FinalModelLoadError("unexpected localizer model class")
    if classifier_class != "HierarchicalBuildingDamageClassifier":
        raise FinalModelLoadError("unexpected classifier model class")

    localizer = DamageResNetUNetMultiTask(pretrained=False)
    classifier = HierarchicalBuildingDamageClassifier(pretrained=False)
    localizer.load_state_dict(
        _required_key(checkpoint, "localizer_state_dict"),
        strict=True,
    )
    classifier.load_state_dict(
        _required_key(checkpoint, "classifier_state_dict"),
        strict=True,
    )
    target_device = torch.device(device)
    localizer.to(target_device).eval()
    classifier.to(target_device).eval()
    return FinalModelBundle(
        localizer=localizer,
        classifier=classifier,
        model_name=str(_required_key(checkpoint, "model_name")),
        model_version=str(_required_key(checkpoint, "model_version")),
    )


def make_final_model_loader():
    """Return a loader factory that resolves ``manifest.weights_path``."""

    def load(manifest: object, device: str) -> FinalModelBundle:
        if isinstance(manifest, Mapping):
            weights_path = manifest.get("weights_path")
        else:
            weights_path = getattr(manifest, "weights_path", None)
        if weights_path is None:
            raise FinalModelLoadError("manifest has no weights_path")
        return load_final_model_bundle(Path(weights_path), device)

    return load
