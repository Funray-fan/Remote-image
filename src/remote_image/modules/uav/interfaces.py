"""R3 无人机正射接口；摄影测量使用成熟工具，不在此训练拼接模型。"""

from pathlib import Path

from remote_image.core.contracts import OrthomosaicQualityReport, OrthomosaicRequest, RasterAsset


def build_orthomosaic(request: OrthomosaicRequest) -> RasterAsset:
    from . import stage3 as _stage3
    return _stage3.build_orthomosaic(request)


def check_orthomosaic(asset: RasterAsset, check_points: Path | None, target_crs: str, min_coverage: float) -> OrthomosaicQualityReport:
    from . import stage3 as _stage3
    return _stage3.check_orthomosaic(asset, check_points, target_crs, min_coverage)
