"""C3 displays the Stage 3 handoff files without rerunning decision analysis."""

from __future__ import annotations

import json
from collections.abc import Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from uuid import uuid4
from weakref import WeakValueDictionary

from remote_image.core.contracts import (
    DecisionComparison, DecisionResult, ExposureReport, FeatureDetail, LayerManifest,
    MapHandle, MapLayer, MapLayerSpec, NetworkReport, OrthomosaicQualityReport, PipelineRunResult, QualityReport,
    PriorityResult, RasterAsset, ReviewQAReport, ReviewResult, RouteResult, StudyArea,
)
from remote_image.core.serialization import from_payload, to_payload
from remote_image.core.validation import validate_contract
from . import stage1 as offline
from .stage1 import VisualizationInputError

REVIEW_COLORS = {
    "reviewed": "#0f766e", "cannot_determine": "#a16207",
    "expired": "#7e22ce", "pending": "#64748b",
}
ROUTE_COLORS = {"candidate": "#047857", "provisional": "#c2410c", "unreachable": "#991b1b"}
ROAD_STATE_COLORS = {"blocked": "#b91c1c", "open": "#15803d", "unknown": "#a16207"}
PRIORITY_COLORS = {
    "low": "#bae6fd", "medium": "#38bdf8", "high": "#1d4ed8", "unknown": "#94a3b8",
}
DRAW_ORDER = {"priority": -1, "effective_road_states": 1, "routes": 2, "rescue_points": 3}


@dataclass
class MapState:
    layers: list[offline.MapLayer] = field(default_factory=list)
    features: dict[str, dict[str, dict]] = field(default_factory=dict)
    summary: dict = field(default_factory=dict)
    route_summary: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Stage3MapHandle(MapHandle):
    event_id: str
    study_area_id: str
    max_raster_side_px: int
    as_of: datetime | None = None
    state: MapState = field(default_factory=MapState, compare=False)
    allowed_root: Path | None = None
    damage_base: Path | None = None
    damage_qa: Path | None = None

    def markup(self, visible_ids: Sequence[str] | None = None, *, public: bool = False) -> str:
        layers = sorted(self.state.layers, key=lambda layer: DRAW_ORDER.get(layer.id.split(":", 1)[1], 0))
        features = {key: value.values() for key, value in self.state.features.items()}
        if public:
            safe = {
                "feature_id", "building_id", "edge_id", "grid_id", "point_id", "point_type", "area_id",
                "object_id", "object_type", "display_status", "display_confirmation", "damage_class",
                "road_status", "status", "start_id", "goal_id", "edge_ids", "rank", "length_m",
                "cost", "confidence", "score", "score_display_band", "components", "weights_used",
                "coverage_ratio", "missing_components", "display_as_of",
            }
            features = {
                key: [{**feature, "properties": {name: value for name, value in feature["properties"].items()
                                                  if name in safe}} for feature in records]
                for key, records in features.items()
            }
        return offline.render_map(
            layers, visible_ids, vector_features=features,
            interactive=True, max_raster_side_px=self.max_raster_side_px,
        )


@dataclass(frozen=True)
class Stage3Case:
    run: PipelineRunResult
    comparison: DecisionComparison
    maps: dict[str, Stage3MapHandle]
    orthomosaic: RasterAsset
    reports: dict[str, dict]
    synthetic: bool


_maps: WeakValueDictionary[str, Stage3MapHandle] = WeakValueDictionary()


def load_layers(manifest: LayerManifest) -> Sequence[MapLayer]:
    validate_contract(manifest)
    for layer in manifest.layers:
        if not layer.path.is_file():
            raise VisualizationInputError(f"找不到图层文件：{layer.layer_id}")
    return tuple(MapLayer(spec) for spec in manifest.layers)


def render_map(
    layers: Sequence[MapLayer], area: StudyArea, display_crs: str,
    max_raster_side_px: int, offline_basemap: Path | None = None,
) -> Stage3MapHandle:
    if display_crs.upper() != "EPSG:3857":
        raise VisualizationInputError("当前离线地图支持 EPSG:3857")
    if type(max_raster_side_px) is not int or max_raster_side_px < 1:
        raise VisualizationInputError("栅格预览边长必须是正整数")
    events = {item.spec.event_id for item in layers}
    if len(events) > 1:
        raise VisualizationInputError("地图图层属于不同事件")
    event_id = next(iter(events), area.identifier)
    if offline_basemap is not None:
        basemap = MapLayer(MapLayerSpec(
            "offline_basemap", event_id, "raster", offline_basemap, display_crs, (), "本地底图",
        ))
        layers = (basemap, *layers)
    return _build_map(layers, event_id, area.identifier, max_raster_side_px)


def _build_map(layers, event_id: str, study_area_id: str, preview_size: int,
               as_of: datetime | None = None) -> Stage3MapHandle:
    handle = Stage3MapHandle(uuid4().hex, event_id, study_area_id, preview_size, as_of)
    add_layers(layers, handle)
    return handle


def add_layers(layers: Sequence[MapLayer], handle: Stage3MapHandle) -> None:
    for item in layers:
        spec = item.spec
        if spec.event_id != handle.event_id:
            raise VisualizationInputError(f"图层 {spec.layer_id} 属于其他事件")
        style = spec.style
        palette = style.get("palette")
        if palette is not None and (
            not isinstance(palette, dict) or not all(isinstance(color, str) for color in palette.values())
        ):
            raise VisualizationInputError(f"图层 {spec.layer_id} 的 palette 必须是颜色映射")
        for key in ("color", "color_property", "source_layer"):
            if style.get(key) is not None and not isinstance(style[key], str):
                raise VisualizationInputError(f"图层 {spec.layer_id} 的 {key} 必须为字符串")
        layer = offline.MapLayer(
            spec.layer_id, spec.title, spec.kind, spec.path, crs=spec.crs,
            visible=style.get("visible", True) is not False,
            color=style.get("color"), color_property=style.get("color_property"),
            palette=palette, source_layer=style.get("source_layer"),
        )
        _register(handle, layer)


def _register(handle: Stage3MapHandle, layer: offline.MapLayer, *, prepare=None, features=None) -> str:
    layer_id = f"{handle.map_id}:{layer.id}"
    if not layer.path.is_file():
        raise VisualizationInputError(f"找不到图层文件：{layer.id}")
    layer = replace(layer, id=layer_id)
    if features is not None:
        handle.state.features[layer_id] = features
    elif layer.kind == "vector":
        indexed = {}
        for count, feature in enumerate(offline._feature_collection(layer)["features"], start=1):
            if not isinstance(feature, dict) or feature.get("type") != "Feature":
                raise VisualizationInputError(f"{layer.title} 含无效要素")
            properties = feature.get("properties")
            if not isinstance(properties, dict):
                raise VisualizationInputError(f"{layer.title} 要素缺少属性")
            if properties.get("event_id", handle.event_id) != handle.event_id:
                raise VisualizationInputError(f"{layer.title} 含其他事件的要素")
            if prepare is None:
                feature_id = properties.get("point_id") or offline._identifier(properties, feature, count)
            else:
                feature_id = prepare(properties)
            feature_id = str(feature_id)
            if feature_id in indexed:
                raise VisualizationInputError(f"{layer.title} 要素 ID 重复：{feature_id}")
            properties["feature_id"] = feature_id
            indexed[feature_id] = feature
        handle.state.features[layer_id] = indexed
    else:
        handle.state.features.pop(layer_id, None)
    for index, current in enumerate(handle.state.layers):
        if current.id == layer_id:
            handle.state.layers[index] = layer
            break
    else:
        handle.state.layers.append(layer)
    _maps[layer_id] = handle
    return layer_id


def register_indexed_layer(handle: Stage3MapHandle, layer: offline.MapLayer, features: dict) -> str:
    return _register(handle, layer, features=features)


def owns_layer(layer_id: str) -> bool:
    return layer_id in _maps


def query_feature(event_id: str, layer_id: str, feature_id: str) -> FeatureDetail:
    handle = _maps.get(layer_id)
    if handle is None or handle.event_id != event_id:
        raise VisualizationInputError("地图图层不存在或事件不一致")
    feature = handle.state.features.get(layer_id, {}).get(feature_id)
    if feature is None:
        raise VisualizationInputError("图层中没有该要素")
    return FeatureDetail(event_id, layer_id, feature_id,
                         deepcopy(feature["properties"]), deepcopy(feature.get("geometry")))


def _result_handle(result, handle: MapHandle) -> Stage3MapHandle:
    if not isinstance(handle, Stage3MapHandle):
        raise VisualizationInputError("请使用公共 render_map 创建地图句柄")
    if result.meta.event_id != handle.event_id or result.meta.study_area_id != handle.study_area_id:
        raise VisualizationInputError("结果与地图的事件或研究区不一致")
    return handle


def _artifact(paths: dict[str, Path], key: str) -> Path:
    try:
        return paths[key]
    except KeyError as exc:
        raise VisualizationInputError(f"结果清单缺少 {key}") from exc


def _id(properties: dict, key: str) -> str:
    value = properties.get(key)
    if not isinstance(value, str) or not value.strip():
        raise VisualizationInputError(f"要素缺少有效的 {key}")
    return value


def _timestamp(value) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.utcoffset() is not None:
            return parsed
    except (AttributeError, TypeError, ValueError):
        pass
    raise VisualizationInputError("核查时间必须为带时区的 ISO 8601 时间")


def _json_properties(properties: dict, *keys: str) -> None:
    """GeoPackage fields may encode arrays and objects as JSON text."""
    for key in keys:
        if isinstance(properties.get(key), str):
            try:
                properties[key] = json.loads(properties[key])
            except ValueError as exc:
                raise VisualizationInputError(f"{key} 不是有效的 JSON") from exc


def render_orthomosaic(asset: RasterAsset, handle: MapHandle) -> str:
    if not isinstance(handle, Stage3MapHandle):
        raise VisualizationInputError("请使用公共 render_map 创建地图句柄")
    layer = offline.MapLayer("orthomosaic", "正射影像（替代）" if asset.is_substitute else "正射影像",
                             "raster", asset.path, crs=asset.coordinate_reference_system,
                             source=asset.source)
    return _register(handle, layer)


def render_review_layer(result: ReviewResult, handle: MapHandle) -> str:
    handle = _result_handle(result, handle)
    as_of = handle.as_of or result.meta.created_at

    def prepare(properties: dict) -> str:
        object_type = properties.get("object_type")
        status = properties.get("review_status")
        if object_type not in ("road", "building") or status not in REVIEW_COLORS or status == "expired":
            raise VisualizationInputError("核查对象类型或原始状态无效")
        reviewed = properties.get("reviewed_at")
        expiry = properties.get("expires_at")
        if reviewed is not None and _timestamp(reviewed) > as_of:
            display_status = "pending"
        elif expiry is not None and _timestamp(expiry) <= as_of and status != "pending":
            display_status = "expired"
        else:
            display_status = status
        properties["display_status"] = display_status
        properties["display_confirmation"] = (
            "confirmed" if display_status == "reviewed"
            and properties.get("confirmation") == "confirmed" else "unconfirmed"
        )
        properties["display_as_of"] = as_of.isoformat()
        return f"{object_type}:{_id(properties, 'object_id')}"

    path = result.artifacts.get("review_layer") or _artifact(result.artifacts, "review_result")
    return _register(handle, offline.MapLayer(
        "review", "人工核查", "vector", path,
        palette=REVIEW_COLORS, color_property="display_status",
    ), prepare=prepare)


def render_routes(result: DecisionResult | RouteResult, handle: MapHandle) -> str:
    handle = _result_handle(result, handle)
    path = result.routes_path if isinstance(result, RouteResult) else _artifact(result.artifacts, "routes")

    def prepare(properties: dict) -> str:
        _json_properties(properties, "blocked_edge_ids", "unknown_edge_ids", "edge_ids")
        if properties.get("route_id") is None:
            start = _id(properties, "start_id")
            goal = _id(properties, "goal_id")
            rank = properties.get("rank")
            if type(rank) is not int or rank < 1:
                raise VisualizationInputError("路线缺少有效 rank")
            properties["display_status"] = "provisional" if properties.get("unknown_edges") else "candidate"
            return json.dumps([start, goal, rank], ensure_ascii=False)
        status = properties.get("status")
        if status not in ROUTE_COLORS:
            raise VisualizationInputError("路线状态应为 candidate、provisional 或 unreachable")
        properties["display_status"] = "provisional" if status == "candidate" and properties.get("uncertain") else status
        return _id(properties, "route_id")

    layer_id = _register(handle, offline.MapLayer(
        "routes", "候选路线", "vector", path, palette=ROUTE_COLORS, color_property="display_status",
    ), prepare=prepare)
    handle.state.route_summary = {}
    if isinstance(result, RouteResult):
        payload = to_payload(result)
        handle.state.route_summary = {key: payload[key] for key in
                                      ("route_count", "unreachable_pairs", "uncertain_count", "cost_mode")}
    else:
        handle.state.route_summary = deepcopy(result.meta.parameters.get("route_result") or {})
    return layer_id


def render_priority_areas(result: DecisionResult | PriorityResult, handle: MapHandle) -> str:
    handle = _result_handle(result, handle)
    path = (result.priority_areas_path if isinstance(result, PriorityResult)
            else _artifact(result.artifacts, "priority_areas"))

    weights = (result.weights_used if isinstance(result, PriorityResult)
               else (result.meta.parameters.get("priority_result") or {}).get("weights_used", {}))

    def prepare(properties: dict) -> str:
        _json_properties(properties, "score_components", "coverage", "weights_used", "components")
        area_id = _id(properties, "grid_id" if "grid_id" in properties else "area_id")
        if properties.get("weights_used") is None:
            properties["weights_used"] = weights.get(area_id)
        score = properties.get("score")
        if score is None:
            bucket = "unknown"
        elif type(score) not in (int, float) or not 0 <= score <= 1:
            raise VisualizationInputError(f"重点区 {area_id} 的得分应为 0–1 或空值")
        elif score < 1 / 3:
            bucket = "low"
        elif score < 2 / 3:
            bucket = "medium"
        else:
            bucket = "high"
        properties["score_display_band"] = bucket
        return area_id

    return _register(handle, offline.MapLayer(
        "priority", "重点区域", "vector", path, palette=PRIORITY_COLORS,
        color_property="score_display_band",
    ), prepare=prepare)


def render_summary(data: Sequence[ExposureReport] | DecisionResult, handle: MapHandle) -> None:
    if isinstance(data, DecisionResult):
        handle = _result_handle(data, handle)
        if "summary" not in data.artifacts:
            handle.state.summary = {
                "event_id": data.meta.event_id, "created_at": data.meta.created_at.isoformat(),
                "parameters": data.meta.parameters, "warnings": list(data.meta.warnings),
            }
            return
        summary = offline.load_summary(data.artifacts["summary"])
        if summary["event_id"] != handle.event_id:
            raise VisualizationInputError("摘要与地图的事件不一致")
        handle.state.summary = summary
    elif isinstance(handle, Stage3MapHandle):
        handle.state.summary = {"exposure_reports": [to_payload(report) for report in data]}
    else:
        raise VisualizationInputError("请使用公共 render_map 创建地图句柄")


def load_stage3_case(run_path: Path, allowed_root: Path) -> Stage3Case:
    """Load v2 envelopes from a C1 run summary and its referenced handoff files."""
    root = allowed_root.resolve()

    def resolve(base: Path, path: Path) -> Path:
        resolved = (base / path).resolve()
        if not resolved.is_relative_to(root):
            raise VisualizationInputError("阶段三产物路径必须位于允许的数据目录内")
        return resolved

    def load(kind, path: Path):
        return from_payload(kind, offline._read_json(path))

    def resolve_handoff(path: Path, item: Path) -> Path:
        return resolve(root if c1_run else path.parent, item)

    def result(kind, path: Path):
        value = load(kind, path)
        return replace(value, artifacts={key: resolve_handoff(path, item)
                                        for key, item in value.artifacts.items()})

    run_path = resolve(root, run_path)
    run = load(PipelineRunResult, run_path)
    if run.stage != "stage3" or run.status == "failed":
        raise VisualizationInputError("请选择可展示的阶段三运行清单")
    c1_run = "run_report" in run.artifacts
    paths = {key: resolve_handoff(run_path, path) for key, path in run.artifacts.items()}
    if c1_run and "orthomosaic_asset" not in paths:
        raise VisualizationInputError("此阶段三清单缺少正射资产描述，请用当前版本重新运行阶段三")
    manifest_path = paths.get("layer_manifest")
    manifest = load(LayerManifest, manifest_path) if manifest_path else LayerManifest(run.event_id, ())
    comparison_path = _artifact(paths, "decision_comparison")
    comparison = load(DecisionComparison, comparison_path)
    if not run.event_id == manifest.event_id == comparison.event_id:
        raise VisualizationInputError("运行、图层清单和决策对照的事件不一致")
    review = result(ReviewResult, _artifact(paths, "review_result"))
    ortho_path = _artifact(paths, "orthomosaic_asset")
    ortho = load(RasterAsset, ortho_path)
    ortho = replace(ortho, path=resolve_handoff(ortho_path, ortho.path))
    decisions = {
        phase: result(DecisionResult, resolve_handoff(comparison_path, snapshot.decision_result_path))
        for phase, snapshot in (("before", comparison.before), ("after", comparison.after))
    }
    reports = {}
    for key, published_key, kind in (
        ("ortho_quality", "orthophoto_quality", OrthomosaicQualityReport),
        ("review_qa", "review_qa", ReviewQAReport),
        ("network_report", "network_report", NetworkReport),
        ("road_state_update", "road_state_update.report", QualityReport),
    ):
        report_path = run.reports.get(published_key) or run.reports.get(key)
        if report_path:
            reports[key] = to_payload(load(kind, resolve_handoff(run_path, report_path)))

    after_meta = decisions["after"].meta
    parameters = after_meta.parameters
    route_options = parameters.get("route_options")
    as_of = route_options.get("as_of") if isinstance(route_options, dict) else None
    as_of = reports.get("road_state_update", {}).get("metrics", {}).get("as_of") or as_of or parameters.get("as_of")
    reference_time = _timestamp(as_of) if as_of is not None else after_meta.created_at
    maps = {}
    for phase, decision in decisions.items():
        # Effective states describe the after snapshot only.
        layers = tuple(replace(spec, path=resolve_handoff(manifest_path, spec.path))
                       for spec in manifest.layers
                       if spec.layer_id not in {
                           "orthophoto", "orthomosaic", "review", "routes", "priority",
                           "before-routes", "before-priority", "after-routes", "after-priority",
                       } and (phase == "after" or spec.layer_id != "effective_road_states"))
        if phase == "after" and not any(spec.layer_id == "effective_road_states" for spec in layers):
            effective = paths.get("road_state_update.effective_road_states")
            if effective:
                layers += (MapLayerSpec("effective_road_states", run.event_id, "vector", effective,
                                        "EPSG:4326", (), "核查后道路状态",
                                        {"color_property": "status", "palette": ROAD_STATE_COLORS}),)
        handle = _build_map(load_layers(replace(manifest, layers=layers)),
                            run.event_id, after_meta.study_area_id, 1024, reference_time)
        render_orthomosaic(ortho, handle)
        render_priority_areas(decision, handle)
        render_review_layer(review, handle)
        route = decision
        route_path = paths.get(f"{phase}_route_result") or decision.artifacts.get("route_result")
        if route_path:
            route = load(RouteResult, route_path)
            route = replace(route, routes_path=resolve(route_path.parent, route.routes_path))
            if route.routes_path != _artifact(decision.artifacts, "routes"):
                raise VisualizationInputError("RouteResult 与 DecisionResult 的路线文件不一致")
        render_routes(route, handle)
        render_summary(decision, handle)
        maps[phase] = handle

    synthetic = any(
        decision.meta.parameters.get("synthetic") is True or decision.meta.parameters.get("fixture_only") is True
        for decision in decisions.values()
    ) or any(handle.state.summary.get("synthetic") is True for handle in maps.values())
    return Stage3Case(run, comparison, maps, ortho, reports, synthetic)
