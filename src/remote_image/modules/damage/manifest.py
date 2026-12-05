"""Typed C2 model manifests and inference option validation."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


DAMAGE_CLASSES = (
    "no-damage",
    "minor-damage",
    "major-damage",
    "destroyed",
    "un-classified",
)


def ordered_class_names(class_map: dict[str, int]) -> tuple[str, ...]:
    if set(class_map) != set(DAMAGE_CLASSES):
        raise ManifestError("class_map must define exactly the five public classes")
    if set(class_map.values()) != set(range(len(DAMAGE_CLASSES))):
        raise ManifestError("class_map indices must be contiguous from 0 to 4")
    return tuple(
        name for name, _ in sorted(class_map.items(), key=lambda item: item[1])
    )


class ManifestError(ValueError):
    """Raised when a model manifest or option violates the C2 contract."""


def _nonempty_string(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ManifestError(f"{field_name} must be a non-empty string")
    return value.strip()


def _finite_number(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ManifestError(f"{field_name} must be numeric")
    result = float(value)
    if result != result or result in (float("inf"), float("-inf")):
        raise ManifestError(f"{field_name} must be finite")
    return result


@dataclass(frozen=True)
class ModelInputSpec:
    sensors: tuple[str, ...]
    bands: tuple[str, ...]
    pixel_size_min_m: float
    pixel_size_max_m: float
    requires_pre_event: bool
    normalization: dict[str, float]
    tile_size_px: int
    nodata_policy: str
    status: str = "draft"
    notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.sensors:
            raise ManifestError("sensors must not be empty")
        if not self.bands:
            raise ManifestError("bands must not be empty")
        if self.pixel_size_min_m <= 0 or self.pixel_size_max_m <= 0:
            raise ManifestError("pixel size bounds must be positive")
        if self.pixel_size_min_m > self.pixel_size_max_m:
            raise ManifestError("pixel_size_min_m must not exceed pixel_size_max_m")
        if self.tile_size_px <= 0:
            raise ManifestError("tile_size_px must be positive")
        if self.status not in {"draft", "confirmed"}:
            raise ManifestError("status must be draft or confirmed")
        if self.status == "confirmed" and not self.normalization:
            raise ManifestError("confirmed input spec requires normalization values")
        if any(
            not isinstance(key, str)
            or isinstance(value, bool)
            or not isinstance(value, (int, float))
            for key, value in self.normalization.items()
        ):
            raise ManifestError("normalization must map strings to finite numbers")

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ModelInputSpec":
        if not isinstance(payload, dict):
            raise ManifestError("ModelInputSpec must be an object")
        return cls(
            sensors=tuple(payload.get("sensors") or ()),
            bands=tuple(payload.get("bands") or ()),
            pixel_size_min_m=float(payload.get("pixel_size_min_m", 0)),
            pixel_size_max_m=float(payload.get("pixel_size_max_m", 0)),
            requires_pre_event=bool(payload.get("requires_pre_event", True)),
            normalization=dict(payload.get("normalization") or {}),
            tile_size_px=int(payload.get("tile_size_px", 0)),
            nodata_policy=_nonempty_string(payload.get("nodata_policy"), "nodata_policy"),
            status=str(payload.get("status", "draft")),
            notes=tuple(payload.get("notes") or ()),
        )

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["sensors"] = list(self.sensors)
        payload["bands"] = list(self.bands)
        payload["notes"] = list(self.notes)
        return payload


@dataclass(frozen=True)
class InferenceOptions:
    tile_size_px: int | None = None
    overlap_ratio: float | None = None
    confidence_threshold: float | None = None
    device: str | None = None
    batch_size: int | None = None

    def __post_init__(self) -> None:
        if self.tile_size_px is not None and self.tile_size_px <= 0:
            raise ManifestError("tile_size_px must be positive")
        if self.overlap_ratio is not None and not 0 <= self.overlap_ratio < 1:
            raise ManifestError("overlap_ratio must be in [0,1)")
        if self.confidence_threshold is not None and not 0 <= self.confidence_threshold <= 1:
            raise ManifestError("confidence_threshold must be in [0,1]")
        if self.batch_size is not None and self.batch_size <= 0:
            raise ManifestError("batch_size must be positive")

    @classmethod
    def from_dict(cls, payload: dict[str, Any] | None) -> "InferenceOptions":
        payload = payload or {}
        if not isinstance(payload, dict):
            raise ManifestError("InferenceOptions must be an object")
        return cls(
            tile_size_px=payload.get("tile_size_px"),
            overlap_ratio=payload.get("overlap_ratio"),
            confidence_threshold=payload.get("confidence_threshold"),
            device=payload.get("device"),
            batch_size=payload.get("batch_size"),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ObjectAggregationSpec:
    geometry_source: str
    id_rule: str
    background_code: int
    damage_class_map: dict[str, int]
    confidence_definition: str
    low_confidence_policy: str
    tile_merge: str = "mean_probability"
    rasterize_all_touched: bool = False

    def __post_init__(self) -> None:
        for field_name in (
            "geometry_source",
            "id_rule",
            "confidence_definition",
            "low_confidence_policy",
            "tile_merge",
        ):
            _nonempty_string(getattr(self, field_name), field_name)
        if set(self.damage_class_map) != set(DAMAGE_CLASSES):
            raise ManifestError(
                "damage_class_map must define exactly the five public damage classes"
            )
        if len(set(self.damage_class_map.values())) != len(DAMAGE_CLASSES):
            raise ManifestError("damage_class_map values must be unique")

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ObjectAggregationSpec":
        if not isinstance(payload, dict):
            raise ManifestError("object_aggregation must be an object")
        return cls(
            geometry_source=_nonempty_string(
                payload.get("geometry_source"), "geometry_source"
            ),
            id_rule=_nonempty_string(payload.get("id_rule"), "id_rule"),
            background_code=int(payload.get("background_code", 255)),
            damage_class_map=dict(payload.get("damage_class_map") or {}),
            confidence_definition=_nonempty_string(
                payload.get("confidence_definition"), "confidence_definition"
            ),
            low_confidence_policy=_nonempty_string(
                payload.get("low_confidence_policy"), "low_confidence_policy"
            ),
            tile_merge=str(payload.get("tile_merge", "mean_probability")),
            rasterize_all_touched=bool(payload.get("rasterize_all_touched", False)),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ModelManifest:
    task: str
    model_name: str
    model_version: str
    weights_path: str
    weights_sha256: str
    input_spec: ModelInputSpec
    class_map: dict[str, int]
    default_options: InferenceOptions
    allowed_options: dict[str, dict[str, Any]]
    object_aggregation: ObjectAggregationSpec
    dependencies: dict[str, str] = field(default_factory=dict)
    training_config: dict[str, Any] = field(default_factory=dict)
    data_manifest: dict[str, Any] = field(default_factory=dict)
    status: str = "draft"
    schema_version: str = "model-manifest-0.1-draft"

    def __post_init__(self) -> None:
        if self.task not in {"building_damage", "building_segmentation"}:
            raise ManifestError(
                "task must be building_damage or building_segmentation"
            )
        for field_name in ("model_name", "model_version", "weights_path"):
            _nonempty_string(getattr(self, field_name), field_name)
        if set(self.class_map) != set(DAMAGE_CLASSES):
            raise ManifestError("class_map must define exactly the five public classes")
        ordered_class_names(self.class_map)
        if self.status not in {"draft", "confirmed"}:
            raise ManifestError("status must be draft or confirmed")
        if self.status == "confirmed" and (
            not self.weights_sha256 or self.input_spec.status != "confirmed"
        ):
            raise ManifestError(
                "confirmed model requires weights hash and confirmed input spec"
            )

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ModelManifest":
        if not isinstance(payload, dict):
            raise ManifestError("ModelManifest must be an object")
        return cls(
            task=_nonempty_string(payload.get("task"), "task"),
            model_name=_nonempty_string(payload.get("model_name"), "model_name"),
            model_version=_nonempty_string(
                payload.get("model_version"), "model_version"
            ),
            weights_path=_nonempty_string(
                payload.get("weights_path"), "weights_path"
            ),
            weights_sha256=str(payload.get("weights_sha256") or ""),
            input_spec=ModelInputSpec.from_dict(payload.get("input_spec") or {}),
            class_map={
                str(name): int(index)
                for name, index in (payload.get("class_map") or {}).items()
            },
            default_options=InferenceOptions.from_dict(
                payload.get("default_options") or {}
            ),
            allowed_options=dict(payload.get("allowed_options") or {}),
            object_aggregation=ObjectAggregationSpec.from_dict(
                payload.get("object_aggregation") or {}
            ),
            dependencies=dict(payload.get("dependencies") or {}),
            training_config=dict(payload.get("training_config") or {}),
            data_manifest=dict(payload.get("data_manifest") or {}),
            status=str(payload.get("status", "draft")),
            schema_version=str(
                payload.get("schema_version", "model-manifest-0.1-draft")
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "status": self.status,
            "task": self.task,
            "model_name": self.model_name,
            "model_version": self.model_version,
            "weights_path": self.weights_path,
            "weights_sha256": self.weights_sha256,
            "input_spec": self.input_spec.to_dict(),
            "class_map": self.class_map,
            "default_options": self.default_options.to_dict(),
            "allowed_options": self.allowed_options,
            "object_aggregation": self.object_aggregation.to_dict(),
            "dependencies": self.dependencies,
            "training_config": self.training_config,
            "data_manifest": self.data_manifest,
        }


def _option_limits(
    manifest: ModelManifest,
    option_name: str,
) -> dict[str, Any] | None:
    limits = manifest.allowed_options.get(option_name)
    if limits is None:
        return None
    if not isinstance(limits, dict):
        raise ManifestError(f"allowed_options.{option_name} must be an object")
    return limits


def _validate_option(
    option_name: str,
    value: Any,
    limits: dict[str, Any] | None,
) -> Any:
    if limits is None:
        return value
    if "enum" in limits and value not in limits["enum"]:
        raise ManifestError(
            f"{option_name}={value!r} is outside allowed enum {limits['enum']}"
        )
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    numeric = float(value)
    if "min" in limits and numeric < float(limits["min"]):
        raise ManifestError(f"{option_name}={numeric} is below min {limits['min']}")
    if "max" in limits and numeric > float(limits["max"]):
        raise ManifestError(f"{option_name}={numeric} exceeds max {limits['max']}")
    return value


def resolve_inference_options(
    manifest: ModelManifest,
    overrides: InferenceOptions | dict[str, Any] | None = None,
) -> InferenceOptions:
    override_options = (
        overrides
        if isinstance(overrides, InferenceOptions)
        else InferenceOptions.from_dict(overrides)
    )
    defaults = manifest.default_options
    values: dict[str, Any] = {}
    for option_name in (
        "tile_size_px",
        "overlap_ratio",
        "confidence_threshold",
        "device",
        "batch_size",
    ):
        override_value = getattr(override_options, option_name)
        default_value = getattr(defaults, option_name)
        chosen = override_value if override_value is not None else default_value
        values[option_name] = _validate_option(
            option_name,
            chosen,
            _option_limits(manifest, option_name),
        )
    resolved = InferenceOptions(**values)
    if resolved.tile_size_px is None:
        resolved = InferenceOptions(
            tile_size_px=manifest.input_spec.tile_size_px,
            overlap_ratio=resolved.overlap_ratio,
            confidence_threshold=resolved.confidence_threshold,
            device=resolved.device,
            batch_size=resolved.batch_size,
        )
    return resolved


def load_model_manifest(path: Path) -> ModelManifest:
    with path.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    return ModelManifest.from_dict(payload)
