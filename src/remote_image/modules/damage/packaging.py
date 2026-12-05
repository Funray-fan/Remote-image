"""Create an immutable model package and its manifest."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

from .manifest import (
    InferenceOptions,
    ModelInputSpec,
    ModelManifest,
    ObjectAggregationSpec,
)


class PackageError(ValueError):
    """Raised when a model package cannot be created safely."""


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def package_model(
    *,
    weights_path: Path,
    spec: ModelInputSpec,
    class_map: dict[str, int],
    evaluation_path: Path,
    output_dir: Path,
    model_name: str,
    model_version: str,
    task: str,
    default_options: InferenceOptions,
    allowed_options: dict[str, dict[str, Any]],
    object_aggregation: ObjectAggregationSpec,
    dependencies: dict[str, str] | None = None,
    training_config: dict[str, Any] | None = None,
    data_manifest: dict[str, Any] | None = None,
    weights_filename: str = "model.pt",
    overwrite: bool = False,
    status: str = "draft",
) -> tuple[ModelManifest, Path]:
    if not weights_path.is_file():
        raise PackageError(f"weights file does not exist: {weights_path}")
    if not evaluation_path.is_file():
        raise PackageError(f"evaluation file does not exist: {evaluation_path}")
    if output_dir.exists() and any(output_dir.iterdir()) and not overwrite:
        raise PackageError(f"output directory is not empty: {output_dir}")
    if status not in {"draft", "confirmed"}:
        raise PackageError("status must be draft or confirmed")
    if status == "confirmed" and spec.status != "confirmed":
        raise PackageError("confirmed package requires a confirmed input spec")
    output_dir.mkdir(parents=True, exist_ok=True)

    target_weights = output_dir / weights_filename
    target_evaluation = output_dir / "evaluation.json"
    target_spec = output_dir / "model_input_spec.json"
    target_manifest = output_dir / "model_manifest.json"
    shutil.copy2(weights_path, target_weights)
    shutil.copy2(evaluation_path, target_evaluation)
    target_spec.write_text(
        json.dumps(spec.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    manifest = ModelManifest(
        task=task,
        model_name=model_name,
        model_version=model_version,
        weights_path=target_weights.name,
        weights_sha256=sha256_file(target_weights),
        input_spec=spec,
        class_map=class_map,
        default_options=default_options,
        allowed_options=allowed_options,
        object_aggregation=object_aggregation,
        dependencies=dependencies or {},
        training_config=training_config or {},
        data_manifest=data_manifest or {},
        status=status,
    )
    target_manifest.write_text(
        json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return manifest, target_manifest
