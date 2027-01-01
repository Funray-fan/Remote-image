"""Effective coverage, including partial pixels and the area outside the flight."""
import rasterio
from pyproj import Transformer
from rasterio.features import shapes
from shapely.geometry import shape
from shapely.ops import transform

from remote_image.core.contracts import QualityReport, RasterAsset, StudyArea
from remote_image.modules.decision.stage1 import _load_area
from remote_image.modules.decision.stage3 import _metric


def measure_aoi_coverage(asset: RasterAsset, area: StudyArea, target_crs: str,
                         minimum: float = 0.9) -> QualityReport:
    if not 0 <= minimum <= 1:
        raise ValueError("minimum must be in [0, 1]")
    _metric(target_crs)
    frame = _load_area(area)
    if frame.crs is None or not frame.is_valid.all():
        raise ValueError("Study area needs valid geometry and CRS")
    boundary = frame.to_crs(target_crs).geometry.union_all()
    if not boundary.area > 0:
        raise ValueError("Empty study area")
    valid = 0.0
    with rasterio.open(asset.path) as src:
        if not src.crs:
            raise ValueError("Missing raster CRS")
        project = Transformer.from_crs(src.crs, target_crs, always_xy=True).transform
        for _, window in src.block_windows(1):
            mask = (src.dataset_mask(window=window) > 0).astype("uint8")
            for polygon, _ in shapes(mask, mask=mask, transform=src.window_transform(window)):
                region = transform(project, shape(polygon))
                valid += region.intersection(boundary).area
    valid = min(valid, boundary.area)
    ratio = valid / boundary.area
    status = "fail" if not valid else "warning" if ratio < minimum else "pass"
    return QualityReport(status=status, metrics=dict(aoi_m2=boundary.area, valid_m2=valid,
        valid_ratio=ratio, minimum=minimum), artifacts={"orthomosaic": asset.path},
        warnings=() if status == "pass" else ("研究区有效覆盖不足，未覆盖部分不得外推。",))
