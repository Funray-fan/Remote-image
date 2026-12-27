"""Read the artifacts registered for one C1 Stage 4 run."""

from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
import re

from remote_image.core.contracts import (
    ApplicabilityReport, DamageResult, DecisionComparison, DecisionResult, LayerManifest, MapLayerSpec,
    PipelineRunResult, RasterAsset, ResultMeta, ReviewResult, StudyArea,
)
from remote_image.core.serialization import from_payload
from remote_image.modules.visualization import interfaces as view
from remote_image.modules.visualization.stage1 import VisualizationInputError, _read_json
from remote_image.modules.visualization.stage3 import ROAD_STATE_COLORS, Stage3MapHandle, add_layers

MANAGED_LAYERS = {
    "orthophoto", "orthomosaic", "review_result", "review", "routes", "priority",
    "before_routes", "after_routes", "before_priority_areas", "after_priority_areas",
    "road_graph", "effective_road_states",
}
ID_PATTERN = re.compile(r"[A-Za-z0-9_-]+")
MODES = {"satellite_pair", "uav_review", "cross_sensor_eval"}
REPORT_KEYS = ("orthophoto_quality", "ortho_clip_quality", "ortho_coverage", "review_qa", "network_report", "road_state_update.report")


def local_path(root: Path, path: Path | str) -> Path:
    if "://" in str(path):
        raise VisualizationInputError("第四阶段只读取项目内的本地文件")
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(root):
        raise VisualizationInputError("路径超出项目目录")
    return resolved


def read_run(root: Path, path: Path) -> tuple[Path, PipelineRunResult]:
    root = root.resolve()
    path = local_path(root, path)
    relative = path.relative_to(root).parts
    if (len(relative) != 5 or relative[0] != "outputs" or relative[2] != "stage4"
            or relative[-1] != "summary.json" or not all(ID_PATTERN.fullmatch(relative[i]) for i in (1, 3))):
        raise VisualizationInputError("请选择 outputs/<事件>/stage4/<批次>/summary.json")
    run = from_payload(PipelineRunResult, _read_json(path))
    if (run.event_id, run.run_id) != (relative[1], relative[3]):
        raise VisualizationInputError("清单事件或批次与目录不一致")
    return path, run


@dataclass(frozen=True)
class Stage4Case:
    path: Path
    run: PipelineRunResult
    mode: str
    study_area_id: str
    as_of: datetime
    artifacts: dict[str, Path]
    workflow: dict
    reports: dict[str, dict]
    layers: LayerManifest
    imagery: dict[str, RasterAsset]
    review: ReviewResult | None
    damage: DamageResult | None
    applicability: ApplicabilityReport | None
    decisions: dict[str, DecisionResult]
    comparison: DecisionComparison | None
    notices: tuple[str, ...]

    def map(self, root: Path, snapshot: str, threshold: float = 0.0) -> tuple[Stage3MapHandle, list[str]]:
        decision = self.decisions.get(snapshot)
        notes = []
        base_layers = [layer for layer in self.layers.layers if layer.layer_id not in MANAGED_LAYERS]
        ortho = self.imagery.get("orthomosaic_asset")
        if ortho and "ortho.ortho_valid_extent" in self.artifacts:
            base_layers.append(self.layer("valid_extent", self.artifacts["ortho.ortho_valid_extent"],
                                          "正射有效区", style={"color": "#0f766e", "visible": False}))
        post = self.imagery.get("satellite_post")
        if post:
            base_layers.insert(0, self.layer("satellite_post", post.path, "灾后卫星影像", kind="raster",
                                             crs=post.coordinate_reference_system, asset_ids=(post.asset_id,)))
        network = decision.artifacts.get("road_network") if decision else self.artifacts.get("road_graph")
        if network:
            base_layers.append(self.layer(
                "effective_road_states", network, "道路状态",
                style={"color_property": "status", "palette": ROAD_STATE_COLORS},
            ))
        if snapshot == "after" and (changes := self.artifacts.get("road_state_update.changes")) and changes.suffix in {".gpkg", ".geojson"}:
            base_layers.append(self.layer("road_changes", changes, "本批道路变更",
                                          style={"color": "#c2410c", "visible": False}))

        area = StudyArea(self.study_area_id, str(self.path))
        # Create the shared map once. Load each registered layer independently so a missing
        # optional file cannot hide available results, and keep the event on empty maps.
        handle = view.render_map((), StudyArea(self.run.event_id, area.boundary), "EPSG:3857", 1024)
        handle = replace(handle, study_area_id=area.identifier, as_of=self.as_of, allowed_root=root,
                         damage_base=self.path.parent,
                         damage_qa=self.artifacts.get("damage.spatial_qa"))

        def add(label, action, *args):
            try:
                action(*args)
            except (OSError, ValueError) as exc:
                notes.append(f"{label}无法展示。{exc}")

        if ortho:
            add("正射影像", view.render_orthomosaic, ortho, handle)
        def add_layer(layer):
            add_layers(view.load_layers(LayerManifest(self.run.event_id, (layer,))), handle)

        for layer in base_layers:
            add(layer.layer_id, add_layer, layer)
        if self.review:
            add("人工核查", view.render_review_layer, self.review, handle)
        if self.damage:
            add("模型预测", view.render_damage_layer, self.run.event_id, self.damage, handle, threshold)
        if decision:
            add("候选路线", view.render_routes, decision, handle)
            add("重点区域", view.render_priority_areas, decision, handle)
            add("决策摘要", view.render_summary, decision, handle)
        return handle, notes

    def layer(self, layer_id, path, title, *, kind="vector", crs="EPSG:4326", asset_ids=(), style=None):
        return MapLayerSpec(layer_id, self.run.event_id, kind, path, crs, asset_ids, title, style or {})


def load_stage4_case(path: Path, root: Path) -> Stage4Case:
    root = root.resolve()
    path, run = read_run(root, path)
    notices = []

    def index(entries):
        found = {}
        for key, location in entries.items():
            resolved = local_path(root, location)
            if resolved.is_file():
                found[key] = resolved
            else:
                notices.append(f"清单登记的文件缺失（{key}）")
        return found

    artifacts = index(run.artifacts)
    reports = index(run.reports)
    manifest_path = reports.get("run_manifest")
    if manifest_path is None or manifest_path.parent != path.parent:
        raise VisualizationInputError("当前批次缺少 C1 第四阶段运行记录")
    workflow = _read_json(manifest_path)
    mode = workflow.get("mode")
    if (workflow.get("event_id"), workflow.get("run_id"), workflow.get("status")) != (
        run.event_id, run.run_id, run.status,
    ) or workflow.get("config_version") != "stage4-proposal-1.1" or mode not in MODES:
        raise VisualizationInputError("C1 运行记录与当前事件、批次或状态不一致")
    if run.stage != ("stage2" if mode == "satellite_pair" else "stage3"):
        raise VisualizationInputError("运行阶段与任务模式不一致")
    study_area_id = workflow.get("study_area_id", "")
    if not ID_PATTERN.fullmatch(study_area_id):
        raise VisualizationInputError("C1 运行记录缺少合法的研究区编号")
    reference = workflow.get("parameters", {}).get("as_of")
    as_of = datetime.fromisoformat(reference.replace("Z", "+00:00")) if reference else run.finished_at
    if as_of.utcoffset() is None:
        raise VisualizationInputError("核查参考时刻缺少时区")

    def descriptor(key, kind, locations=artifacts):
        location = locations.get(key)
        if location is None:
            return None
        if not location.is_relative_to(path.parent):
            raise VisualizationInputError(f"{key} 属于其他批次")
        return from_payload(kind, _read_json(location))

    registered = set(artifacts.values()) | set(reports.values())

    def result(key, kind):
        item = descriptor(key, kind)
        if item is None:
            return None
        if (item.meta.event_id, item.meta.study_area_id) != (run.event_id, study_area_id):
            raise VisualizationInputError(f"{key} 的事件或研究区与当前批次不一致")
        links = index(item.artifacts)
        for name, link in links.items():
            if link not in registered:
                raise VisualizationInputError(f"{key}.{name} 未登记在本批运行清单")
        return replace(item, artifacts=links)

    imagery = {}
    for key in ("orthomosaic_asset", "satellite_pre", "satellite_post"):
        asset = descriptor(key, RasterAsset)
        if asset is not None:
            if key.startswith("satellite") and asset.source_type != "satellite":
                raise VisualizationInputError("双时相影像来源与卫星模式不一致")
            asset_path = local_path(root, asset.path)
            if not asset_path.is_file():
                notices.append(f"影像文件缺失（{key}）")
                continue
            imagery[key] = replace(asset, path=asset_path,
                                   footprint=local_path(root, asset.footprint) if asset.footprint else None)

    layers = descriptor("layer_manifest", LayerManifest) or LayerManifest(run.event_id, ())
    if layers.event_id != run.event_id or any(layer.event_id != run.event_id for layer in layers.layers):
        raise VisualizationInputError("图层清单含其他事件")
    layers = replace(layers, layers=tuple(replace(layer, path=local_path(root, layer.path)) for layer in layers.layers))
    comparison = descriptor("decision_comparison", DecisionComparison)
    if comparison is not None:
        if comparison.event_id != run.event_id:
            raise VisualizationInputError("决策前后对照属于其他事件")
        for phase in ("before", "after"):
            expected = local_path(root, getattr(comparison, phase).decision_result_path)
            if expected != artifacts.get(f"{phase}_decision"):
                raise VisualizationInputError(f"{phase} 决策快照与本批登记不一致")
    decisions = {phase: decision for phase in ("before", "after")
                 if (decision := result(f"{phase}_decision", DecisionResult)) is not None}

    review = result("review_descriptor", ReviewResult)
    if review is None and "review_result" in artifacts:
        # Older C1 runs registered the joined vector directly.
        review = ReviewResult({"review_layer": artifacts["review_result"]},
                              ResultMeta("2.0", run.event_id, study_area_id, (), "manual_uav_review", "1.0"))
    applicability = descriptor("applicability", ApplicabilityReport, reports)
    if applicability is not None and (
        "orthomosaic_asset" not in imagery or applicability.asset_id != imagery["orthomosaic_asset"].asset_id
    ):
        raise VisualizationInputError("模型适用性报告与本批正射资产不一致")

    return Stage4Case(
        path, run, mode, study_area_id, as_of, artifacts, workflow,
        {key: _read_json(reports[key]) for key in REPORT_KEYS if key in reports},
        layers, imagery, review, result("damage_result", DamageResult), applicability,
        decisions, comparison, tuple(notices),
    )
