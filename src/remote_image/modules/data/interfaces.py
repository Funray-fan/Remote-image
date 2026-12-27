"""R1 数据登记和预处理接口。算法实现由 R1 在这些边界内补充。

资产登记、状态更新与按研究区裁切已在 ``ortho.py`` 实现（阶段三 R1），
此处只做契约签名到实现的绑定；SAR 预处理和栅格配准仍等待对应阶段补齐。
"""

from pathlib import Path

from remote_image.core.contracts import (
    AssetRecord, AssetStatus, GridSpec, PreparedInputs, RasterAsset,
    RasterValidationReport, ResamplingName, SARPreparedAsset,
    SARPreprocessSpec, StudyArea,
)
from remote_image.modules.data import ortho as _ortho
from remote_image.modules.data import model_inputs as _model_inputs
from remote_image.modules.data import preparation as _preparation


def register_asset(asset: RasterAsset, record: AssetRecord, catalog: Path) -> AssetRecord:
    return _ortho.register_asset(asset, record, catalog)


def update_asset_status(catalog: Path, asset_id: str, status: AssetStatus, note: str | None = None) -> AssetRecord:
    return _ortho.update_asset_status(catalog, asset_id, status, note)


def validate_raster(asset: RasterAsset, area: StudyArea, required_bands: tuple[str, ...] = ()) -> RasterValidationReport:
    raise NotImplementedError("R1: 检查文件、CRS、覆盖范围、波段和时间")


def preprocess_sar(source_path: Path, input_record: AssetRecord, spec: SARPreprocessSpec, output_dir: Path) -> SARPreparedAsset:
    raise NotImplementedError("R1: 按产品状态输出明确标注的 gamma0_db 或 sigma0_db，并生成处理报告")


def prepare_pair(pre: RasterAsset, post: RasterAsset, area: StudyArea, target_crs: str, grid: GridSpec, resampling: ResamplingName, output_dir: Path) -> PreparedInputs:
    return _preparation.prepare_pair(pre, post, area, target_crs, grid, resampling, output_dir)


def prepare_model_inputs(pre: RasterAsset | None, post: RasterAsset, area: StudyArea, spec, output_dir: Path) -> PreparedInputs:
    return _model_inputs.prepare_model_inputs(pre, post, area, spec, output_dir)


def clip_to_area(asset: RasterAsset, area: StudyArea, target_crs: str, output_path: Path, resampling: ResamplingName) -> RasterAsset:
    return _ortho.clip_to_area(asset, area, target_crs, output_path, resampling)
