"""C2 数据集、训练、评估、打包、推理和阶段三无人机门禁接口。"""

from pathlib import Path

from remote_image.core.contracts import (
    ApplicabilityReport, ClassMap, DamageRequest, DamageResult, DatasetBundle,
    DatasetManifest, DatasetSplit, EvaluationReport, InferenceOptions,
    ModelArtifact, ModelInputSpec, ModelManifest, RasterAsset, TrainingConfig,
)
from .uav import (
    UavInferenceDisabled,
    UavManifestResolutionError,
    check_applicability as _check_uav_applicability,
    predict_uav as _predict_uav,
    register_uav_manifest,
)


def build_dataset(manifest: DatasetManifest) -> DatasetBundle:
    """按事件和分组隔离样本，并拒绝重复输入与跨划分泄漏。"""

    from .dataset import build_dataset as implementation

    return implementation(manifest)


def train_model(dataset: DatasetBundle, config: TrainingConfig) -> ModelArtifact:
    """按固定种子离线训练；实验策略由显式 CLI 或环境变量选择。"""

    from .training import train_model as implementation

    return implementation(dataset, config)


def evaluate_model(artifact: ModelArtifact, split: DatasetSplit) -> EvaluationReport:
    """在冻结划分上汇总给定轮廓预测并生成 v2 EvaluationReport。"""

    from .stage4 import evaluate_model as implementation

    return implementation(artifact, split)


def package_model(artifact: ModelArtifact, spec: ModelInputSpec, class_map: ClassMap, evaluation: EvaluationReport, output_dir: Path) -> ModelManifest:
    """创建不可变模型版本目录并生成 v2 ``ModelManifest``。"""

    from .stage4_packaging import package_model_stage4

    return package_model_stage4(artifact, spec, class_map, evaluation, output_dir)


def predict(request: DamageRequest, options: InferenceOptions) -> DamageResult:
    """统一卫星预测入口，按清单校验后调用现有适配器。"""

    from .prediction import predict as implementation

    return implementation(request, options)


def check_applicability(
    manifest: ModelManifest,
    asset: RasterAsset,
) -> ApplicabilityReport:
    """按传感器、波段、分辨率和时相生成无人机模型适用性报告。"""

    # Accept the previous stub's argument order while exposing the v1.6 order.
    if isinstance(manifest, RasterAsset) and hasattr(asset, "input_spec"):
        manifest, asset = asset, manifest
    return _check_uav_applicability(manifest, asset)


def predict_uav(
    request: DamageRequest,
    options: InferenceOptions,
    *,
    manifest: ModelManifest | None = None,
    predictor=None,
    project_root: str | Path | None = None,
) -> DamageResult:
    """仅在适用性明确通过后执行无人机模型辅助。"""

    return _predict_uav(
        request,
        options,
        manifest=manifest,
        predictor=predictor,
        project_root=project_root,
    )
