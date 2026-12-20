"""Stage 3 controls and evidence panels for the C3 Streamlit map."""

import json
import re
from dataclasses import replace
from pathlib import Path
from tempfile import mkdtemp

import streamlit as st

from remote_image.core.serialization import to_payload
from remote_image.modules.visualization.interfaces import query_feature
from remote_image.modules.visualization.stage3 import load_stage3_case
from remote_image.workflows.stage3 import load_stage3_config, run_stage3

REVIEW_LABELS = {"reviewed": "已核查", "cannot_determine": "无法判定", "expired": "已过期", "pending": "未核查"}
ROUTE_LABELS = {"candidate": "候选", "provisional": "待核实", "unreachable": "不可达"}
PRIORITY_LABELS = {"low": "低", "medium": "中", "high": "高", "unknown": "未知"}


@st.cache_resource(show_spinner=False)
def _demo_case(root: Path) -> Path:
    output = root / "work" / "stage3-demo"
    output.mkdir(parents=True, exist_ok=True)
    config = load_stage3_config(root / "configs" / "c1-stage3.example.json")
    config = replace(config, output_dir=Path(mkdtemp(prefix="run-", dir=output)))
    result = run_stage3(config)
    return root / result.artifacts["summary"]


def _comparison(comparison) -> None:
    st.subheader("核查前后对照")
    if not comparison.inputs_and_parameters_match:
        st.warning("上游记录的输入或参数不一致，无法据此评估核查前后的变化。")
    fields = {
        "reachable_goal_count": "可达目标数",
        "mean_distance_m": "同端点平均距离（m）",
        "mean_detour_ratio": "同端点平均绕行比",
        "unknown_edge_length_m": "未知边长度（m）",
        "confirmed_blocked_crossings": "穿越确认阻断边次数",
    }
    st.table([
        {"指标": label, "核查前": _value(getattr(comparison.before, key)),
         "核查后": _value(getattr(comparison.after, key))}
        for key, label in fields.items()
    ])
    if comparison.inputs_and_parameters_match:
        st.caption(f"共同可达端点对数：{len(comparison.comparable_pairs)}")
        st.text("新增可达：" + ("、".join(comparison.newly_reachable_goal_ids) or "无"))
        st.text("新增不可达：" + ("、".join(comparison.newly_unreachable_goal_ids) or "无"))
    if comparison.before.confirmed_blocked_crossings or comparison.after.confirmed_blocked_crossings:
        st.error("上游结果报告路线穿越确认阻断边，请复核决策产物。")
    for warning in comparison.warnings:
        st.warning(warning)


def _value(value) -> str:
    if value is None:
        return "未知"
    return f"{value:.3g}" if isinstance(value, float) else str(value)


def _detail(event_id: str, layers, handle, phase: str) -> None:
    st.subheader("要素查询")
    queryable = {layer.id.split(":", 1)[1]: layer for layer in layers if handle.state.features.get(layer.id)}
    if not queryable:
        st.info("所选图层没有可查询的要素。")
        return
    layer_kind = st.selectbox("图层", list(queryable), format_func=lambda key: queryable[key].title,
                              key=f"s3-layer-{phase}")
    layer_id = queryable[layer_kind].id
    feature_id = st.selectbox("要素 ID", sorted(handle.state.features[layer_id]),
                              index=None, key=f"s3-feature-{phase}-{layer_kind}")
    if feature_id is None:
        return
    props = query_feature(event_id, layer_id, feature_id).properties
    if layer_id.endswith(":review"):
        st.text(
            f"{'建筑' if props['object_type'] == 'building' else '道路'} · "
            f"{REVIEW_LABELS[props['display_status']]}\n"
            f"判读人：{_value(props.get('reviewer_id'))}\n"
            f"证据：{_value(props.get('evidence_uri'))}\n"
            f"有效期至：{_value(props.get('expires_at'))}"
        )
    elif layer_id.endswith(":routes"):
        st.text(
            f"{_value(props.get('from_id'))} → {_value(props.get('to_id'))}\n"
            f"成本：{_value(props.get('cost'))} {_value(props.get('cost_unit'))}\n"
            f"距离：{_value(props.get('distance_m'))} m\n"
            f"状态：{ROUTE_LABELS[props['display_status']]}\n"
            f"受阻边：{_value(props.get('blocked_edge_ids'))}\n"
            f"未知边：{_value(props.get('unknown_edge_ids'))}"
        )
    elif layer_id.endswith(":priority"):
        st.text(f"得分：{_value(props.get('score'))}\n理由：{_value(props.get('reason'))}")
        components = props.get("score_components") or {}
        for code, label in (("damage", "灾损"), ("population", "人口"), ("access", "可达性")):
            st.text(f"{label}分项：{_value(components.get(code))}")
        st.text(f"覆盖率：{_value(props.get('coverage'))}")
        st.text(f"实际权重：{_value(props.get('weights_used'))}")
    with st.expander("要素原始属性"):
        st.json(props)


def show_stage3(root: Path, show_map) -> None:
    st.title("无人机核查与救援分析")
    with st.sidebar:
        mode = st.radio("阶段三数据", ["合成演示", "道路核查与重算", "本地运行结果"], key="s3-mode")
        path_value, reload_case = "", False
        if mode == "本地运行结果":
            path_value = st.text_input("阶段三运行清单", placeholder="outputs/<event_id>/stage3/summary.json",
                                       key="s3-path")
            reload_case = st.button("重新加载运行结果")
    if mode == "道路核查与重算":
        from app.live_review import live_review
        live_review(root)
        return
    if mode == "本地运行结果" and not path_value.strip():
        st.info("请在侧栏填写阶段三运行清单的路径。")
        return
    try:
        run_path = _demo_case(root) if mode == "合成演示" else Path(path_value.strip())
        loaded_path, case = st.session_state.get("s3-case", (None, None))
        if loaded_path != run_path or reload_case:
            st.session_state.pop("s3-case", None)
            case = load_stage3_case(run_path, root)
            st.session_state["s3-case"] = run_path, case
        with st.sidebar:
            phase = st.radio("决策快照", ["before", "after"], index=1,
                             format_func={"before": "核查前", "after": "核查后"}.get, key="s3-snapshot")
            handle = case.maps[phase]
            visible = [layer for layer in handle.state.layers if st.checkbox(
                layer.title, layer.visible, key=f"s3-visible-{phase}-{layer.id.split(':', 1)[1]}"
            )]
        markup = handle.markup([layer.id for layer in visible])
    except (ValueError, OSError) as exc:
        st.error(f"阶段三数据加载失败。{exc}")
        return

    st.text(f"事件：{case.run.event_id}  运行：{case.run.run_id}  状态：{case.run.status}")
    st.caption(f"生成时间 {case.run.finished_at.isoformat()} · 核查参考时间 {handle.as_of.isoformat()}")
    if case.synthetic:
        st.warning("当前为合成功能演示。地图、路线和得分均为预设数据。")
    if case.orthomosaic.is_substitute:
        st.info(f"替代影像 · {case.orthomosaic.source} · {case.orthomosaic.source_type}")
    else:
        st.caption(f"影像来源 {case.orthomosaic.source} · {case.orthomosaic.source_type}")
    if case.orthomosaic.quality_notes:
        st.text(case.orthomosaic.quality_notes)
    if "ortho_quality" not in case.reports:
        st.info("正射质量报告缺失，绝对定位精度未知。")
    st.caption("候选路线与通行状态需结合现场核实。地图中的人工核查图层为两次快照共用的证据参照。")
    show_map(markup)

    legend_labels = {
        "review": ("人工核查", REVIEW_LABELS), "routes": ("候选路线", ROUTE_LABELS),
        "priority": ("重点区域", PRIORITY_LABELS),
        "effective_road_states": ("道路状态", {"blocked": "阻断", "open": "通行", "unknown": "未知"}),
    }
    for layer in visible:
        kind = layer.id.split(":", 1)[1]
        if kind in legend_labels and layer.palette:
            title, labels = legend_labels[kind]
            swatches = " · ".join(
                f'<span style="color:{color}">■</span> {labels[key]}'
                for key, color in layer.palette.items()
                if key in labels and re.fullmatch(r"#[0-9a-fA-F]{6}", color)
            )
            if swatches:
                st.markdown(f"<small>{title}　{swatches}</small>", unsafe_allow_html=True)
    _detail(case.run.event_id, visible, handle, phase)

    summary = handle.state.summary
    metrics = summary.get("metrics") or summary.get("statistics") or {}
    route_summary = {**summary, **metrics, **handle.state.route_summary}
    st.subheader("路线与不可达目标")
    st.text(f"成本模式：{_value(route_summary.get('cost_mode'))}　待核实路线数："
            f"{_value(route_summary.get('uncertain_count'))}")
    unreachable = route_summary.get("unreachable_pairs")
    if unreachable is None:
        st.info("当前交接未提供不可达端点对。")
    elif not unreachable:
        st.caption("上游未报告不可达端点对。")
    else:
        for start, goal in unreachable:
            st.text(f"{start} → {goal}")
    _comparison(case.comparison)

    st.subheader("运行摘要与质量记录")
    for warning in dict.fromkeys((*case.run.warnings, *summary.get("warnings", []))):
        st.warning(warning)
    for key, label in (
        ("ortho_quality", "正射质量"), ("review_qa", "核查 QA"),
        ("network_report", "路网质量"), ("road_state_update", "道路状态更新"),
    ):
        report = case.reports.get(key)
        if report is not None:
            with st.expander(f"{label} · {report['status']}"):
                st.json(report)
    with st.expander("运行摘要、数据缺口和参数", expanded=True):
        st.json(summary)
    left, middle, right = st.columns(3)
    left.download_button("下载当前摘要", json.dumps(summary, ensure_ascii=False, indent=2),
                         "summary.json", "application/json")
    middle.download_button("下载核查前后对照", json.dumps(to_payload(case.comparison), ensure_ascii=False, indent=2),
                          "decision_comparison.json", "application/json")
    right.download_button("下载运行清单", json.dumps(to_payload(case.run), ensure_ascii=False, indent=2),
                          "pipeline_run.json", "application/json")
