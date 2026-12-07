"""C2 building-damage inference and packaging utilities."""

from .building_aggregation import (
    AggregationError,
    BuildingPrediction,
    aggregate_probabilities_for_footprints,
)
from .contract_check import ContractTestReport, check_adapter_contract
from .evaluation import (
    EvaluationInputError,
    evaluate_classification,
    read_class_map,
)
from .final_model_loader import (
    FinalModelBundle,
    FinalModelLoadError,
    load_final_model_bundle,
    make_final_model_loader,
)
from .inference import (
    InferenceError,
    predict_and_write,
    run_sliding_window_prediction,
)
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
from .tiling import TileBox, merge_probability_tiles, plan_tiles, softmax

__all__ = [
    "AggregationError",
    "BuildingPrediction",
    "ContractTestReport",
    "DAMAGE_CLASSES",
    "EvaluationInputError",
    "FinalModelBundle",
    "FinalModelLoadError",
    "InferenceError",
    "InferenceOptions",
    "ManifestError",
    "ModelInputSpec",
    "ModelManifest",
    "ObjectAggregationSpec",
    "PackageError",
    "TileBox",
    "aggregate_probabilities_for_footprints",
    "check_adapter_contract",
    "evaluate_classification",
    "load_model_manifest",
    "load_final_model_bundle",
    "make_final_model_loader",
    "merge_probability_tiles",
    "package_model",
    "plan_tiles",
    "predict_and_write",
    "read_class_map",
    "resolve_inference_options",
    "run_sliding_window_prediction",
    "sha256_file",
    "softmax",
]
