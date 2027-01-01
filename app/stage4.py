"""Stage 4 task submission and offline review of C1 run summaries."""

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
import csv
import html
import json
import re

import streamlit as st

from remote_image.core.contracts import PipelineRunResult
from remote_image.core.serialization import to_payload
from remote_image.modules.visualization.interfaces import query_feature, show_building_detail
from remote_image.modules.visualization.stage2 import DAMAGE_CLASSES
from remote_image.modules.visualization.stage4 import ID_PATTERN, load_stage4_case, local_path
from remote_image.workflows.stage4 import load_stage4_config, run_output_dir, run_stage4

ENTRIES = ("卫星双时相", "已有正射", "原始航片任务")
STATES = {"success": "完成", "partial": "部分完成", "failed": "失败"}
STEPS = {
    "read_flight_metadata": "清点航片清单及采集来源",
    "build_orthomosaic": "重建正射",
    "register_ortho": "登记及裁切正射",
    "load_ortho_asset": "读取已登记正射",
    "check_orthomosaic": "检查正射质量",
    "measure_aoi_coverage": "检查研究区覆盖",
    "validate_satellite_pair": "核对双时相影像网格",
    "load_model_manifest": "读取模型清单",
    "check_applicability": "检查模型适用性",
    "predict_satellite": "卫星双图推理",
    "predict_cross_sensor": "跨源推理",
    "create_review_layer": "生成待核查模板",
    "ingest_review": "导入人工核查",
    "qa_review": "核查证据质检",
    "join_uav_review": "关联人工证据",
    "before_decision": "读取基准路网并计算路线",
    "update_road_states": "应用本批道路核查",
    "after_decision": "独立重算路线及重点区",
    "compare_decisions": "核对共同可达端点",
}
STEP_STATE = {"pass": "通过", "fail": "未完成", "running": "进行中"}
SOURCES = {"satellite": "卫星影像", "uav_orthomosaic": "无人机正射", "public_orthomosaic": "公开正射"}
REVIEW_STATES = {"reviewed": "已判读", "pending": "待核查", "cannot_determine": "无法判定", "expired": "已过期"}
ROAD_STATES = {"open": "通行", "blocked": "阻断", "unknown": "未知"}
PHASES = {"input": "影像与核查", "before": "核查前", "after": "核查后"}
PRIVATE_PATH = re.compile(r"(?i)(?:file:///[^\s,，)]+|[A-Z]:[\\/][^\r\n\"'，；)]*|(?<![\w./])/(?:home|Users|tmp|private|mnt)/[^\s,，)]+)")


@dataclass
class Job:
    future: Future[PipelineRunResult] | None = None
    steps: dict[str, str] = field(default_factory=dict)
    lock: Lock = field(default_factory=Lock)

    def record(self, step: str, status: str) -> None:
        with self.lock:
            self.steps[step] = status


@st.cache_resource
def _workers():
    return ThreadPoolExecutor(max_workers=1, thread_name_prefix="stage4"), {}, Lock()


def _submit(config) -> Path:
    destination = run_output_dir(config, "summary.json")
    executor, jobs, lock = _workers()
    with lock:
        if destination in jobs or destination.parent.exists():
            raise ValueError("已有同事件、同编号批次。请打开历史批次，或为新任务填写新编号。")
        job = jobs[destination] = Job()
        job.future = executor.submit(run_stage4, config, on_step=job.record)
    return destination


def _runs(root: Path) -> dict[str, list[Path]]:
    _, jobs, lock = _workers()
    with lock:
        paths = set(jobs)
    # Include interrupted runs so their state can be diagnosed after restarting Streamlit.
    paths.update(path / "summary.json" for path in (root / "outputs").glob("*/stage4/*") if path.is_dir())
    runs = {}
    for path in sorted(paths, reverse=True):
        if not path.is_relative_to(root / "outputs") or path.resolve() != path:
            continue
        event = path.parts[-4]
        if ID_PATTERN.fullmatch(event) and ID_PATTERN.fullmatch(path.parent.name):
            runs.setdefault(event, []).append(path)
    return runs


def _public(value) -> str:
    return PRIVATE_PATH.sub("[本地路径]", str(value))


def _value(value, unit="") -> str:
    if value is None:
        return "未知"
    return f"{value:.4g}{unit}" if isinstance(value, (float, int)) else str(value)


def _load_request(root, path, entry):
    config = load_stage4_config(local_path(root, path), root)
    if entry == ENTRIES[0] and config.mode == "satellite_pair":
        return config
    if entry != ENTRIES[0] and config.mode in {"uav_review", "cross_sensor_eval"}:
        raw = config.orthomosaic_request is not None
        if raw == (entry == ENTRIES[2]):
            return config
    raise ValueError("入口与任务 JSON 中的模式或正射输入类型不一致")


def show_stage4(project_root: Path, config_path: Path | None = None) -> PipelineRunResult | None:
    """Submit one validated C1 request, or recover an existing run from disk."""
    root = project_root.resolve()
    st.markdown("<style>.stMainBlockContainer{padding-top:3.8rem;padding-bottom:2rem}</style>", unsafe_allow_html=True)
    st.subheader("第四阶段 · 灾情核查与救援")
    from app.stage4_acceptance import FLIGHT, show_acceptance
    spaces = ["运行新任务", "查看历史批次"]
    if (root / FLIGHT).is_file() and config_path is None:
        spaces.insert(0, "验收展示")
    workspace = st.radio("工作区", spaces, horizontal=True, key="stage4-workspace")
    if workspace == "验收展示":
        show_acceptance(root)
        return None
    if workspace == "查看历史批次":
        _history(root)
        return None

    source = st.radio("影像来源", ("卫星双时相", "无人机灾后核查"), horizontal=True, key="stage4-source")
    if source == ENTRIES[0]:
        entry = source
        st.caption("读取同事件、同像元网格的灾前和灾后卫星影像。")
    else:
        entry = st.radio("无人机输入", ENTRIES[1:], horizontal=True)
        st.caption("已有正射使用登记后的资产。原始航片由本机配置的重建引擎处理。")
    with st.form(f"stage4-request-{entry}"):
        default = str(config_path) if config_path else ""
        value = st.text_input("项目内任务 JSON 路径", value=default, placeholder="configs/stage4_request.json")
        submitted = st.form_submit_button("校验并运行", type="primary")
    st.caption("提交前请在资产台账中核对事件、采集时间与来源。无人机任务可在无卫星图、无权重时生成待核查模板。")
    if not submitted:
        return None
    try:
        if not value.strip():
            raise ValueError("请填写任务 JSON 路径")
        config = _load_request(root, Path(value.strip()), entry)
        path = run_output_dir(config, "summary.json")
        if path.parent.exists():
            raise ValueError("已有同事件、同编号批次。请打开历史批次，或为新任务填写新编号。")
        if config.orthomosaic_request is not None:
            _submit(config)
            st.success(f"已提交 {config.event_id} / {config.run_id}。可在「查看历史批次」恢复。")
            return _watch(root, path)
        with st.spinner("C1 正在校验输入和运行任务…"):
            result = run_stage4(config)
        _show_run(root, path)
        return result
    except (OSError, ValueError, TypeError, ImportError) as exc:
        st.error(f"任务未能提交或加载。{_public(exc)}")
        return None


def _history(root: Path) -> None:
    runs = _runs(root)
    if not runs:
        st.info("还没有第四阶段批次。运行任务后，可从此页恢复本机结果。")
        return
    event = st.selectbox("事件", runs)
    path = st.selectbox("批次", runs[event], format_func=lambda item: item.parent.name, key=f"stage4-run-{event}")
    _, jobs, lock = _workers()
    with lock:
        job = jobs.get(path)
    if job and not job.future.done():
        _watch(root, path)
    elif job and job.future.exception():
        st.error(f"任务无法启动。{_public(job.future.exception())}")
    elif path.is_file():
        _show_run(root, path)
    else:
        st.warning("批次未写出完成清单。请检查运行日志，并用新批次编号重新运行。")


@st.fragment(run_every="2s")
def _watch(root: Path, path: Path) -> PipelineRunResult | None:
    _, jobs, lock = _workers()
    with lock:
        job = jobs[path]
    if job.future.done():
        if error := job.future.exception():
            st.error(f"任务无法启动。{_public(error)}")
            return None
        st.info(f"批次已结束。请打开「查看历史批次」查看 {path.parts[-4]} / {path.parent.name} 的完整结果。")
        return job.future.result()
    with job.lock:
        steps = job.steps.copy()
    if not steps:
        st.info("等待本机重建队列。")
    else:
        st.table([{"步骤": STEPS.get(name, name), "状态": STEP_STATE[state]} for name, state in steps.items()])
    return None


def _show_run(root: Path, path: Path) -> None:
    try:
        case = load_stage4_case(path, root)
        _case(root, case)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        st.error(f"无法读取该批次。{_public(exc)}")


def _case(root, case) -> None:
    run = case.run
    key = f"stage4-{run.event_id}-{run.run_id}"
    st.header(f"{run.event_id} / {run.run_id}")
    st.caption(f"{STATES[run.status]}　·　研究区 {case.study_area_id}　·　核查参考时刻 {case.as_of.isoformat()}")
    if run.warnings or case.notices:
        with st.expander("运行限制与告警", expanded=run.status == "failed"):
            for notice in (*run.warnings, *case.notices):
                st.warning(_public(notice))
    if "steps" in case.workflow and case.workflow["steps"]:
        with st.expander("运行步骤与耗时"):
            st.table([{"步骤": STEPS.get(step["name"], step["name"]), "状态": STEP_STATE.get(step["status"], step["status"]),
                       "耗时（秒）": step.get("duration_seconds")} for step in case.workflow["steps"]])
    summary = to_payload(run)
    summary["warnings"] = [_public(warning) for warning in run.warnings]
    st.download_button("下载本批运行清单", json.dumps(summary, ensure_ascii=False, indent=2),
                       f"{run.event_id}-{run.run_id}-summary.json", "application/json", key=f"{key}-summary")
    if run.status == "failed":
        st.error("运行失败。请根据步骤和原因修复输入，再使用新批次运行。")
        return

    _imagery(case)
    if case.applicability:
        report = case.applicability
        suitability = {"applicable": "适用", "not_applicable": "不适用", "unknown": "未知"}[report.applicability]
        if report.status == "fail" and report.applicability == "applicable":
            suitability = "检查失败"
        st.info(f"模型适用性为{suitability} · {report.model_name} {report.model_version}")
    if case.damage is None:
        message = ("本批没有可展示的模型输出。可在地图下按建筑编号独立判读。"
                   if case.mode == "satellite_pair" else "本批没有可展示的模型输出。可下载核查模板进行人工判读。")
        if case.mode != "satellite_pair" and "review_template" not in case.artifacts:
            message = "本批没有灾损预测结果，仅展示已登记的正射与核查资料。"
        st.info(message)
    _review_template(case, key)

    snapshots = list(case.decisions) or ["input"]
    if case.decisions:
        st.caption("本批核查使用配置中的基础路网独立重算。道路和重点区仅供现场核实与调度参考。")
    initial = snapshots.index("after") if run.event_id == "c3_stage4_demo_uav" and "after" in snapshots else 0
    snapshot = st.radio("地图视图", snapshots, index=initial, format_func=PHASES.get, horizontal=True,
                        key=f"{key}-snapshot")
    threshold = 0.0
    if case.damage and case.mode != "satellite_pair":
        threshold = st.slider("预测显示置信度下限", 0.0, 1.0, 0.0, key=f"{key}-confidence")
    handle, notices = case.map(root, snapshot, threshold)
    for note in notices:
        st.warning(_public(note))
    if not handle.state.layers:
        st.info("本批暂无已登记的地图图层。")
        return

    if case.comparison:
        _comparison(case.comparison)
    elif case.decisions:
        st.caption("当前批次未登记可比的决策对照，分别展示各快照的原始结果。")
    _route_tables(handle)
    if snapshot == "after" and (changes := case.artifacts.get("road_state_update.changes")) and changes.suffix == ".csv":
        with changes.open(encoding="utf-8-sig", newline="") as source:
            display = {"edge_id", "status", "old_status", "new_status", "previous_status", "effective_status",
                       "confirmation", "accepted", "reason", "reason_code", "reviewed_at"}
            rows = [{key: _public(value) for key, value in row.items() if key in display}
                    for row in csv.DictReader(source)]
        with st.expander("本批路段状态变更"):
            if rows:
                st.dataframe(rows, hide_index=True)
            else:
                st.caption("没有登记路段状态变更。")
    layers = {layer.id.split(":", 1)[1]: layer for layer in handle.state.layers
              if case.mode != "satellite_pair" or layer.color_property != "damage_class"}
    visible = st.multiselect("地图图层", list(layers),
                             default=[code for code, layer in layers.items() if layer.visible and layer.color_property != "damage_class"],
                             format_func=lambda code: layers[code].title, key=f"{key}-layers-{snapshot}")
    if case.mode == "satellite_pair":
        from app.stage4_review import show_satellite_review

        show_satellite_review(root, case, handle, key)
    _map_and_export(case, handle, layers, visible, key, snapshot)
    _feature_panel(case, handle, layers, visible, key, snapshot)


def _imagery(case) -> None:
    labels = {"orthomosaic_asset": "灾后核查影像", "satellite_pre": "灾前影像", "satellite_post": "灾后影像"}
    for kind, asset in case.imagery.items():
        st.text(f"{labels[kind]}　{SOURCES[asset.source_type]}　·　{_public(asset.source)}")
        acquired = asset.acquired_at.isoformat() if asset.acquired_at else "未知"
        st.caption(f"采集时间 {acquired}　·　像元大小 {_value(asset.pixel_size_m, ' m')}")
        if asset.is_substitute:
            st.warning("当前影像为登记的替代或合成材料。")
        if asset.quality_notes:
            st.caption(_public(asset.quality_notes))
    if "orthomosaic_asset" in case.imagery:
        quality = case.reports.get("orthophoto_quality", {}).get("metrics", {})
        coverage = case.reports.get("ortho_coverage", {}).get("metrics", {})
        fraction = coverage.get("valid_ratio", coverage.get("coverage_ratio"))
        pixels = quality.get("valid_pixel_fraction")
        coverage_label = f"{fraction:.2%}" if isinstance(fraction, (int, float)) else "未知"
        pixel_label = f"{pixels:.2%}" if isinstance(pixels, (int, float)) else "未知"
        cols = st.columns(3)
        cols[0].metric("研究区有效覆盖", coverage_label)
        cols[1].metric("正射有效像元", pixel_label)
        cols[2].metric("水平 RMSE", _value(quality.get("horizontal_rmse_m"), " m"))
        if fraction is None or fraction < 0.9:
            st.caption("图像透明区及研究区内无影像处为未知范围。可在地图图层中查看已登记的正射有效区。")
        if quality.get("horizontal_rmse_m") is None:
            st.caption("缺少独立检查点结果，定位精度未知。")
    if case.reports.get("review_qa"):
        report = case.reports["review_qa"]
        with st.expander("人工证据质检"):
            st.write("质检状态", report.get("status", "未知"))
            for warning in report.get("warnings", ()):
                st.text(_public(warning))


def _review_template(case, key) -> None:
    template = case.artifacts.get("review_template")
    if template is None:
        return
    st.subheader("人工核查模板")
    st.caption("按模板填写判读状态和证据。将 CSV 与同名清单放在一起，在任务 JSON 填写 review_path 后用新批次编号导入。")
    for field, label, mime in (("review_template", "下载核查 CSV", "text/csv"),
                               ("review_template_manifest", "下载模板清单", "application/json")):
        if path := case.artifacts.get(field):
            st.download_button(label, path.read_bytes(), path.name, mime, key=f"{key}-{field}")


def _comparison(comparison) -> None:
    st.subheader("道路核查前后对照")
    if not comparison.inputs_and_parameters_match:
        st.warning("前后输入或参数不一致。当前对照无法用于归因。")
        return
    st.caption(f"共同可达端点对 {len(comparison.comparable_pairs)} 组")
    fields = (("reachable_goal_count", "可达目标数"), ("mean_distance_m", "共同端点平均距离（m）"),
              ("mean_detour_ratio", "共同端点平均绕行比"), ("unknown_edge_length_m", "未知边长度（m）"),
              ("confirmed_blocked_crossings", "穿越确认阻断边次数"))
    st.table([{"指标": label, "核查前": _value(getattr(comparison.before, attr)),
               "核查后": _value(getattr(comparison.after, attr))} for attr, label in fields])
    st.text("新增不可达目标　" + ("、".join(comparison.newly_unreachable_goal_ids) or "无"))
    st.text("新增可达目标　" + ("、".join(comparison.newly_reachable_goal_ids) or "无"))
    if comparison.before.confirmed_blocked_crossings or comparison.after.confirmed_blocked_crossings:
        st.error("上游报告有候选路线穿越确认阻断边，请复核路线。")


def _route_tables(handle) -> None:
    info = handle.state.route_summary
    if not info:
        return
    unit = {"distance": "m", "time": "秒", "risk_weighted": "风险加权 m"}.get(info.get("cost_mode"), "未知")
    routes = next((items for key, items in handle.state.features.items() if key.endswith(":routes")), {})
    if routes:
        table = [{
            "起点": row.get("start_id", row.get("from_id")), "终点": row.get("goal_id", row.get("to_id")),
            "顺序": row.get("rank"), "候选长度（m）": row.get("length_m", row.get("distance_m")),
            f"成本（{unit}）": row.get("cost"), "路段": row.get("edge_ids"), "未知边数": row.get("unknown_edges"),
        } for feature in routes.values() if (row := feature["properties"])]
        if len(table) <= 10:
            st.table(table)
        else:
            st.dataframe(table, hide_index=True)
    if pairs := info.get("unreachable_pairs"):
        st.warning("不可达端点")
        st.table([{"起点": start, "目标": goal} for start, goal in pairs])


def _map_and_export(case, handle, layers, visible, key, snapshot) -> None:
    from app.main import _show_map

    active = [layers[code].id for code in visible]
    try:
        markup = handle.markup(active, public=True)
    except ValueError as exc:
        st.error(f"地图无法预览。{_public(exc)}")
        return
    for code in visible:
        colors = layers[code].palette or {}
        if not colors or layers[code].kind != "vector":
            continue
        labels = {**REVIEW_STATES, **ROAD_STATES,
                  **{kind: value[0] for kind, value in DAMAGE_CLASSES.items()},
                  "candidate": "候选", "provisional": "待确认", "unreachable": "不可达",
                  "low": "低", "medium": "中", "high": "高"}
        swatches = "　".join(
            f'<span style="color:{color}">■</span> {html.escape(labels.get(name, name))}'
            for name, color in colors.items() if re.fullmatch(r"#[0-9a-fA-F]{6}", color)
        )
        st.markdown(f"{html.escape(layers[code].title)}　{swatches}", unsafe_allow_html=True)
    _show_map(markup)
    title = html.escape(f"{case.run.event_id} / {case.run.run_id} · {PHASES[snapshot]}")
    page = f'<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>{title}</title><h1>{title}</h1>{markup}</html>'
    st.download_button("下载当前离线地图", page, f"{case.run.event_id}-{case.run.run_id}-{snapshot}.html",
                       "text/html", key=f"{key}-map-{snapshot}")


def _feature_panel(case, handle, layers, visible, key, snapshot) -> None:
    query = [code for code in visible if handle.state.features.get(layers[code].id)]
    if not query:
        return
    with st.expander("查询已加载要素"):
        code = st.selectbox("图层", query, format_func=lambda item: layers[item].title,
                            key=f"{key}-lookup-layer-{snapshot}")
        layer = layers[code]
        feature_id = st.selectbox("对象编号", sorted(handle.state.features[layer.id]), index=None,
                                  key=f"{key}-lookup-{snapshot}-{code}")
        if feature_id is None:
            return
        lookup = show_building_detail if layer.color_property == "damage_class" else query_feature
        props = lookup(case.run.event_id, layer.id, feature_id).properties
        if code == "review":
            st.write(REVIEW_STATES.get(props["display_status"], props["display_status"]),
                     "已确认" if props["display_confirmation"] == "confirmed" else "未确认")
            evidence = props.get("evidence_uri")
            if evidence:
                st.text(f"证据索引　{_public(evidence)}")
            if props.get("expires_at"):
                st.text(f"有效期至　{props['expires_at']}")
        if code == "priority":
            st.write("分项", props.get("components", props.get("score_components")))
            st.write("缺失项", props.get("missing_components") or "无记录")
            st.write("实际权重", props.get("weights_used") or "无记录")
        visible_fields = ("damage_class", "confidence", "road_status", "status", "edge_ids",
                          "length_m", "cost", "score", "coverage_ratio")
        details = {field: props[field] for field in visible_fields if props.get(field) is not None}
        if details:
            st.json(details)
