"""C3 地图与查询接口；只展示标准结果，不重新计算科学指标。"""

from collections.abc import Sequence
from pathlib import Path

from remote_image.core.contracts import (
    DamageResult, DecisionResult, ExposureReport, FeatureDetail, LayerId,
    LayerManifest, MapHandle, MapLayer, PriorityResult, RasterAsset,
    ReviewResult, RouteResult, StudyArea,
)
from . import stage3


def load_layers(manifest: LayerManifest) -> Sequence[MapLayer]:
    return stage3.load_layers(manifest)


def render_map(layers: Sequence[MapLayer], area: StudyArea, display_crs: str, max_raster_side_px: int, offline_basemap: Path | None = None) -> MapHandle:
    return stage3.render_map(layers, area, display_crs, max_raster_side_px, offline_basemap)


def render_summary(data: Sequence[ExposureReport] | DecisionResult, handle: MapHandle) -> None:
    stage3.render_summary(data, handle)


def query_feature(event_id: str, layer_id: str, feature_id: str) -> FeatureDetail:
    return stage3.query_feature(event_id, layer_id, feature_id)


def render_damage_layer(event_id: str, result: DamageResult, handle: MapHandle, confidence_display_threshold: float) -> LayerId:
    from .public_stage2 import render_damage_layer as render
    return render(event_id, result, handle, confidence_display_threshold)


def show_building_detail(event_id: str, layer_id: str, building_id: str) -> FeatureDetail:
    from .public_stage2 import show_building_detail as detail
    if stage3.owns_layer(layer_id):
        return stage3.query_feature(event_id, layer_id, building_id)
    return detail(event_id, layer_id, building_id)


def render_orthomosaic(asset: RasterAsset, handle: MapHandle) -> LayerId:
    return stage3.render_orthomosaic(asset, handle)


def render_review_layer(result: ReviewResult, handle: MapHandle) -> LayerId:
    return stage3.render_review_layer(result, handle)


def render_routes(result: DecisionResult | RouteResult, handle: MapHandle) -> LayerId:
    return stage3.render_routes(result, handle)


def render_priority_areas(result: DecisionResult | PriorityResult, handle: MapHandle) -> LayerId:
    return stage3.render_priority_areas(result, handle)
