"""C2 building-damage inference and packaging utilities."""

from importlib import import_module

from .baseline_adapter import EmptyBaselineDamageAdapter
from .contract_check import ContractTestReport, check_adapter_contract
from .manifest import (
    DAMAGE_CLASSES,
    InferenceOptions,
    ManifestError,
    ModelInputSpec,
    ModelManifest,
    ObjectAggregationSpec,
    load_model_manifest,
    resolve_inference_options,
)
from .packaging import PackageError, package_model, sha256_file
from .uav import (
    UavInferenceDisabled,
    UavManifestResolutionError,
    check_applicability,
    predict_uav,
    register_uav_manifest,
)

# Keep stage one and manifest tooling usable without C2's numerical dependencies.
_OPTIONAL_EXPORTS = {
    "AggregationError": "building_aggregation",
    "BuildingPrediction": "building_aggregation",
    "aggregate_probabilities_for_footprints": "building_aggregation",
    "DatasetAudit": "dataset",
    "DatasetBuildError": "dataset",
    "audit_dataset": "dataset",
    "build_dataset": "dataset",
    "write_dataset_audit": "dataset",
    "DetectedObject": "evaluation",
    "EvaluationInputError": "evaluation",
    "ObjectMatch": "evaluation",
    "ObjectMatchResult": "evaluation",
    "evaluate_classification": "evaluation",
    "evaluate_object_lists": "evaluation",
    "geometry_iou": "evaluation",
    "match_objects": "evaluation",
    "read_class_map": "evaluation",
    "FinalModelBundle": "final_model_loader",
    "FinalModelLoadError": "final_model_loader",
    "load_final_model_bundle": "final_model_loader",
    "make_final_model_loader": "final_model_loader",
    "InferenceError": "inference",
    "predict_and_write": "inference",
    "run_sliding_window_prediction": "inference",
    "evaluate_model": "stage4",
    "evaluate_end_to_end": "stage4",
    "evaluate_end_to_end_groups": "stage4",
    "evaluate_footprint_predictions": "stage4",
    "TileBox": "tiling",
    "merge_probability_tiles": "tiling",
    "plan_tiles": "tiling",
    "softmax": "tiling",
}


def __getattr__(name: str):
    if name not in _OPTIONAL_EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(f".{_OPTIONAL_EXPORTS[name]}", __name__), name)

__all__ = [
    "AggregationError",
    "BuildingPrediction",
    "ContractTestReport",
    "DAMAGE_CLASSES",
    "DatasetAudit",
    "DatasetBuildError",
    "DetectedObject",
    "EmptyBaselineDamageAdapter",
    "EvaluationInputError",
    "FinalModelBundle",
    "FinalModelLoadError",
    "InferenceError",
    "InferenceOptions",
    "ManifestError",
    "ModelInputSpec",
    "ModelManifest",
    "ObjectAggregationSpec",
    "ObjectMatch",
    "ObjectMatchResult",
    "PackageError",
    "TileBox",
    "UavInferenceDisabled",
    "UavManifestResolutionError",
    "aggregate_probabilities_for_footprints",
    "audit_dataset",
    "build_dataset",
    "check_applicability",
    "check_adapter_contract",
    "evaluate_end_to_end",
    "evaluate_end_to_end_groups",
    "evaluate_classification",
    "evaluate_footprint_predictions",
    "evaluate_model",
    "evaluate_object_lists",
    "geometry_iou",
    "load_model_manifest",
    "load_final_model_bundle",
    "make_final_model_loader",
    "match_objects",
    "merge_probability_tiles",
    "package_model",
    "plan_tiles",
    "predict_and_write",
    "predict_uav",
    "read_class_map",
    "resolve_inference_options",
    "register_uav_manifest",
    "run_sliding_window_prediction",
    "sha256_file",
    "softmax",
    "write_dataset_audit",
]
