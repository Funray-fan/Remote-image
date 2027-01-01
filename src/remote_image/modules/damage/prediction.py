"""Unified C2 satellite prediction entry point.

The wrapper resolves the exact immutable model version named in the request,
validates all inputs against that manifest, optionally creates building
candidates with the existing localizer, and then delegates to
``HierarchicalDamageAdapter.predict``.
"""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import re
from typing import Any

from remote_image.core.contracts import (
    DamageRequest,
    DamageResult,
    InferenceOptions,
    ModelManifest,
)
from remote_image.core.damage_validation import (
    validate_damage_output,
    validate_request_for_manifest,
)
from remote_image.core.model_manifest import (
    load_model_manifest,
    merge_inference_options,
)


_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]+$")


class PredictionError(ValueError):
    """Raised when the requested model cannot safely run."""


def _project_roots() -> tuple[Path, ...]:
    candidates: list[Path] = []
    starts = (Path.cwd().resolve(), Path(__file__).resolve().parents[4])
    for start in starts:
        for parent in (start, *start.parents):
            if (parent / "pyproject.toml").is_file() and parent not in candidates:
                candidates.append(parent)
            if parent.parent == parent:
                break
    if not candidates:
        raise PredictionError("cannot locate project root containing pyproject.toml")
    return tuple(candidates)


def _find_model_manifest(request: DamageRequest) -> tuple[ModelManifest, Path]:
    if not _SAFE_ID.fullmatch(request.model_name) or not _SAFE_ID.fullmatch(
        request.model_version
    ):
        raise PredictionError(
            "model_name and model_version may only contain letters, digits, '.', '_' and '-'"
        )
    matches: list[tuple[ModelManifest, Path]] = []
    errors: list[str] = []
    for project_root in _project_roots():
        directory = project_root / "models" / "manifests"
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.json")):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                errors.append(f"{path}: {exc}")
                continue
            if (
                payload.get("model_name") == request.model_name
                and payload.get("model_version") == request.model_version
            ):
                try:
                    manifest = load_model_manifest(path, project_root=project_root)
                except Exception as exc:
                    errors.append(f"{path}: {exc}")
                    continue
                matches.append((manifest, project_root))
    unique = {(manifest.weights_sha256, path): (manifest, root) for manifest, root in matches}
    if not unique:
        detail = f"; candidates invalid: {errors[:3]}" if errors else ""
        raise PredictionError(
            f"no valid model manifest found for "
            f"{request.model_name}@{request.model_version}{detail}"
        )
    if len(unique) > 1:
        raise PredictionError(
            f"multiple model packages match {request.model_name}@{request.model_version}"
        )
    manifest, project_root = next(iter(unique.values()))
    return manifest, project_root


def _build_adapter(
    manifest: ModelManifest,
    device: str,
    output_root: Path,
):
    try:
        from .final_adapter import HierarchicalDamageAdapter
    except ImportError as exc:
        raise PredictionError(
            "PyTorch is required for real model prediction; install the optical dependencies"
        ) from exc
    return HierarchicalDamageAdapter.from_manifest(
        manifest,
        device=device,
        output_root=output_root,
    )


def _safe_event_dir(request: DamageRequest) -> str:
    event = re.sub(r"[^A-Za-z0-9._-]+", "_", request.event_id).strip("._")
    if not event:
        raise PredictionError("event_id cannot produce a safe output directory")
    return event


def _read_ordered_rgb(asset, required_bands: tuple[str, ...]) -> Any:
    import numpy as np
    import rasterio

    if not asset.path.is_file():
        raise PredictionError(f"raster does not exist: {asset.path}")
    if not required_bands:
        required_bands = ("R", "G", "B")
    with rasterio.open(asset.path) as dataset:
        band_names = tuple(asset.bands)
        if not band_names:
            raise PredictionError(f"{asset.asset_id} does not declare band order")
        indices = []
        for band in required_bands:
            if band not in band_names:
                raise PredictionError(
                    f"{asset.asset_id} is missing required band {band!r}"
                )
            indices.append(band_names.index(band) + 1)
        return np.asarray(
            dataset.read(indexes=indices),
            dtype=np.float32,
        )


def _locate_candidates(
    request: DamageRequest,
    adapter: Any,
    output_root: Path,
) -> Path:
    """Run the existing localizer and write candidate building polygons."""

    if request.pre_event is None:
        raise PredictionError("the localizer requires a pre-event raster")
    try:
        import geopandas as gpd
        import rasterio
        from remote_image.workflows.local_optical import locate
    except ImportError as exc:
        raise PredictionError(
            "rasterio and geopandas are required for automatic localization"
        ) from exc
    if not hasattr(adapter, "bundle") or not hasattr(adapter.bundle, "localizer"):
        raise PredictionError("adapter does not expose the packaged localizer")

    pre = _read_ordered_rgb(request.pre_event, ("R", "G", "B"))
    post = _read_ordered_rgb(request.post_event, ("R", "G", "B"))
    if pre.shape != post.shape:
        raise PredictionError("pre-event and post-event raster shapes differ")
    with rasterio.open(request.post_event.path) as post_dataset:
        transform = post_dataset.transform
    polygons = locate(adapter, pre, post, transform)
    if not polygons:
        raise PredictionError("model localizer found no building candidates")

    output_dir = (
        adapter.output_dir_for_event(request.event_id)
        if hasattr(adapter, "output_dir_for_event")
        else output_root / _safe_event_dir(request) / "stage2"
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    candidate_path = output_dir / "model_candidates.gpkg"
    frame = gpd.GeoDataFrame(
        {
            "building_id": [f"B{index:05d}" for index in range(1, len(polygons) + 1)]
        },
        geometry=polygons,
        crs=request.post_event.coordinate_reference_system,
    )
    frame.to_file(candidate_path, layer="buildings", driver="GPKG")
    return candidate_path


def predict(request: DamageRequest, options: InferenceOptions) -> DamageResult:
    """Predict damage for one exact model version without silent fallback."""

    if not isinstance(request, DamageRequest):
        raise PredictionError("request must be a DamageRequest")
    if not isinstance(options, InferenceOptions):
        raise PredictionError("options must be InferenceOptions")
    manifest, project_root = _find_model_manifest(request)
    effective_options = merge_inference_options(manifest, options)
    device = str(effective_options.device or manifest.inference_defaults.device or "cpu")
    output_root = (project_root / "outputs").resolve()
    adapter = _build_adapter(manifest, device, output_root)
    if (getattr(adapter, "name", None), getattr(adapter, "version", None)) != (
        manifest.model_name,
        manifest.model_version,
    ):
        raise PredictionError("adapter identity does not match the model manifest")

    effective_request = request
    if request.building_footprints is None:
        candidate_path = _locate_candidates(request, adapter, output_root)
        effective_request = replace(request, building_footprints=candidate_path)
    validate_request_for_manifest(effective_request, manifest)
    result = adapter.predict(effective_request, effective_options)
    report = validate_damage_output(effective_request, manifest, result)
    if not report.valid:
        raise PredictionError(
            "prediction result failed v2 validation: " + "; ".join(report.errors)
        )
    return result
