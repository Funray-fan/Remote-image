"""C2 Stage 4 immutable model packaging.

The public package contract deliberately keeps weights and metadata together
for reproducible handoff, while ``weights_path`` points at the immutable copy
inside the new version directory. Existing model directories are never
overwritten.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from importlib import metadata
import json
import platform
from pathlib import Path
import shutil
from typing import Any

from remote_image.core.contracts import (
    ClassMap,
    EvaluationReport,
    InferenceLimits,
    InferenceOptions,
    ModelArtifact,
    ModelInputSpec,
    ModelManifest,
    ObjectAggregationSpec,
)
from remote_image.core.serialization import to_payload
from remote_image.core.validation import validate_contract

from .manifest import DAMAGE_CLASSES


class Stage4PackageError(ValueError):
    """Raised when a model version cannot be packaged safely."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _project_root(output_dir: Path) -> Path:
    output_dir = output_dir.resolve()
    for parent in (output_dir, *output_dir.parents):
        if (parent / "pyproject.toml").is_file():
            return parent
    raise Stage4PackageError(
        "new package must be placed below a project root containing pyproject.toml"
    )


def _relative_to_root(path: Path, root: Path) -> Path:
    try:
        return path.resolve().relative_to(root.resolve())
    except ValueError as exc:
        raise Stage4PackageError(
            f"packaged file escapes project root: {path}"
        ) from exc


def _validate_class_map(class_map: ClassMap) -> dict[str, str]:
    if not isinstance(class_map, dict):
        raise Stage4PackageError("class_map must be a mapping")
    if set(class_map) != {str(index) for index in range(5)}:
        raise Stage4PackageError(
            "class_map keys must be the canonical indices '0' through '4'"
        )
    values = [class_map[str(index)] for index in range(5)]
    if values != list(DAMAGE_CLASSES):
        raise Stage4PackageError(
            "class_map values must follow the public damage class order"
        )
    return {str(index): str(class_map[str(index)]) for index in range(5)}


def _dependencies() -> dict[str, str]:
    result: dict[str, str] = {"python": platform.python_version()}
    requirements = {
        "torch": ">=2.1",
        "numpy": ">=1.24",
        "rasterio": ">=1.3",
        "geopandas": ">=0.14",
        "shapely": ">=2.0",
        "Pillow": ">=10.0",
    }
    for distribution, requirement in requirements.items():
        try:
            result[distribution] = metadata.version(distribution)
        except metadata.PackageNotFoundError:
            result[distribution] = f"not installed at packaging time; required {requirement}"
    return result


def _copy_evaluation_artifacts(
    evaluation: EvaluationReport,
    output_dir: Path,
) -> list[str]:
    """Copy small report evidence while rejecting missing paths.

    ``evaluation`` itself is rewritten from the supplied contract object. Any
    other declared artifact, including a fixed sample when present, is copied
    under ``evidence/`` with a stable suffix.
    """

    copied: list[str] = []
    evidence_dir = output_dir / "evidence"
    for key, source in sorted(evaluation.artifacts.items()):
        if key == "evaluation":
            continue
        source = Path(source)
        if not source.is_file():
            raise Stage4PackageError(
                f"evaluation artifact {key!r} does not exist: {source}"
            )
        evidence_dir.mkdir(parents=True, exist_ok=True)
        suffix = source.suffix or ".bin"
        target = evidence_dir / f"{key}{suffix}"
        shutil.copy2(source, target)
        copied.append(key)
    return copied


def package_model_stage4(
    artifact: ModelArtifact,
    spec: ModelInputSpec,
    class_map: ClassMap,
    evaluation: EvaluationReport,
    output_dir: Path,
) -> ModelManifest:
    """Create a new immutable version directory and v2 ``ModelManifest``."""

    validate_contract(artifact)
    validate_contract(spec)
    validate_contract(evaluation)
    canonical_class_map = _validate_class_map(class_map)
    if not spec.sensors or not spec.bands:
        raise Stage4PackageError("sensor and band lists must not be empty")
    if not 0 < spec.pixel_size_min_m <= spec.pixel_size_max_m:
        raise Stage4PackageError("pixel-size range is invalid")
    if spec.tile_size_px <= 0:
        raise Stage4PackageError("tile_size_px must be positive")

    source_weights = Path(artifact.weights_path)
    if not source_weights.is_file():
        raise Stage4PackageError(f"weights file does not exist: {source_weights}")
    expected_sha = artifact.weights_sha256.lower()
    actual_source_sha = _sha256_file(source_weights).lower()
    if actual_source_sha != expected_sha:
        raise Stage4PackageError(
            "artifact weights SHA-256 does not match the supplied weights file"
        )

    output_dir = Path(output_dir).resolve()
    if output_dir.exists() and any(output_dir.iterdir()):
        raise Stage4PackageError(
            f"model version directory already exists and is not empty: {output_dir}"
        )
    output_dir.mkdir(parents=True, exist_ok=True)
    project_root = _project_root(output_dir)

    weights_name = f"model{source_weights.suffix or '.pt'}"
    target_weights = output_dir / weights_name
    target_evaluation = output_dir / "evaluation.json"
    target_spec = output_dir / "model_input_spec.json"
    target_manifest = output_dir / "model_manifest.json"
    shutil.copy2(source_weights, target_weights)
    copied_evidence = _copy_evaluation_artifacts(evaluation, output_dir)

    inference_defaults = InferenceOptions(
        tile_size_px=spec.tile_size_px,
        overlap_ratio=0.25,
        confidence_threshold=0.3,
        device="cpu",
        batch_size=1,
    )
    inference_limits = InferenceLimits(
        tile_size_min_px=1,
        tile_size_max_px=max(1024, spec.tile_size_px),
        allowed_tile_sizes_px=(spec.tile_size_px,),
        overlap_ratio_max=0.75,
        confidence_threshold_min=0.0,
        confidence_threshold_max=1.0,
        allowed_devices=("cpu", "cuda"),
        batch_size_max=16,
    )
    aggregation = ObjectAggregationSpec(
        geometry_source="model_localization",
        id_rule="stable building_id from request footprints or model-localized candidates",
        background_code=255,
        damage_class_map=dict(canonical_class_map),
        confidence_definition="mean_class_probability",
        low_confidence_policy="un-classified",
        tile_merge_rule="mean_probability_over_valid_overlap",
        empty_pixel_policy="un-classified_null_confidence_with_reason",
    )
    manifest = ModelManifest(
        model_name=artifact.model_name,
        model_version=artifact.model_version,
        task=artifact.task,
        weights_path=_relative_to_root(target_weights, project_root),
        weights_sha256=_sha256_file(target_weights),
        input_spec=spec,
        inference_defaults=inference_defaults,
        inference_limits=inference_limits,
        object_aggregation=aggregation,
        class_map=dict(canonical_class_map),
        dependencies=_dependencies(),
        evaluation_path=_relative_to_root(target_evaluation, project_root),
    )
    validate_contract(manifest)
    target_spec.write_text(
        json.dumps(to_payload(spec), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    target_evaluation.write_text(
        json.dumps(to_payload(evaluation), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    target_manifest.write_text(
        json.dumps(to_payload(manifest), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    package_receipt = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source_weights": str(source_weights),
        "weights_sha256": manifest.weights_sha256,
        "copied_evaluation_evidence": copied_evidence,
        "immutable_version": manifest.model_version,
    }
    (output_dir / "package_receipt.json").write_text(
        json.dumps(package_receipt, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return manifest
