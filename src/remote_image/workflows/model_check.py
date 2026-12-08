"""Verify a delivered C2 checkpoint on the acceptance machine."""

import json
from pathlib import Path

from remote_image.modules.damage.packaging import sha256_file


def check_c2_package(project_root: Path) -> dict:
    root = project_root.resolve()
    manifest_path = root / "models/manifests/damage-two-stage-hierarchical-r50-v1.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    weights = (root / manifest["weights_path"]).resolve()
    if not weights.is_relative_to(root):
        raise ValueError("模型路径必须位于项目目录")
    if sha256_file(weights) != manifest["weights_sha256"]:
        raise ValueError("权重 SHA-256 与交付清单不一致")

    import torch
    from remote_image.modules.damage.final_model_loader import load_final_model_bundle

    bundle = load_final_model_bundle(weights, "cpu")
    if (bundle.model_name, bundle.model_version) != (
        manifest["model_name"], manifest["model_version"]
    ):
        raise ValueError("权重模型身份与清单不一致")
    with torch.inference_mode():
        pre = torch.zeros(1, 3, 64, 64)
        post = torch.zeros_like(pre)
        mask = torch.ones(1, 1, 64, 64)
        localizer = bundle.localizer(pre, post)
        classifier = bundle.classifier(pre, post, mask)
    expected = {
        "building_logits": [1, 1, 64, 64],
        "damage_logits": [1, 4, 64, 64],
    }
    actual = {key: list(value.shape) for key, value in localizer.items()}
    grading = {key: list(value.shape) for key, value in classifier.items()}
    if actual != expected or grading != {"damage_logits": [1, 2], "severity_logits": [1, 3]}:
        raise ValueError("模型输出尺寸与交付说明不一致")
    return {
        "model_name": bundle.model_name,
        "model_version": bundle.model_version,
        "weights_sha256": manifest["weights_sha256"],
        "device": "cpu",
        "strict_load": "pass",
        "input": "synthetic tensors, 64 x 64",
        "localizer": actual,
        "classifier": grading,
    }
