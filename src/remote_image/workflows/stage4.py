"""C1 Stage 4 runtime: satellite, UAV review, and controlled cross-sensor modes."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Literal
from urllib.parse import urlsplit

from remote_image.core.contracts import (
    AssetRecord,
    DamageRequest,
    DamageResult,
    DecisionComparison,
    DecisionRequest,
    DecisionResult,
    EvaluationReport,
    InferenceOptions,
    LayerManifest,
    MapLayerSpec,
    NetworkSpec,
    OrthomosaicQualityReport,
    OrthomosaicRequest,
    PipelineRunResult,
    PriorityResult,
    PrioritySpec,
    RasterAsset,
    ResultMeta,
    ReviewQAReport,
    ReviewResult,
    ReviewSpec,
    RoadGraph,
    RoadStateUpdateResult,
    RouteOptions,
    RouteResult,
    StudyArea,
    utc_now,
)
from remote_image.core.model_manifest import load_model_manifest
from remote_image.core.serialization import from_payload, to_payload
from remote_image.core.validation import validate_contract, validate_payload
from remote_image.workflows.stage3 import write_run_summary


CONFIG_VERSION = "stage4-proposal-1.1"
MODES = frozenset({"satellite_pair", "uav_review", "cross_sensor_eval"})
_ID = re.compile(r"^[A-Za-z0-9_-]+$")
_CONFIG_KEYS = frozenset({
    "config_version", "mode", "event_id", "study_area_id", "run_id",
    "area_path", "target_crs", "assets_path", "pre_event_id",
    "post_satellite_id", "damage_result_path", "ortho_asset_path",
    "orthomosaic_request", "buildings_path", "roads_path",
    "rescue_points_path", "population_path", "review_path", "as_of",
    "model_manifest_path", "allow_cross_sensor_inference", "unknown_policy",
})


@dataclass(frozen=True)
class Stage4Config:
    """Validated Stage 4 request plus the loader-injected project root."""

    config_version: str
    mode: Literal["satellite_pair", "uav_review", "cross_sensor_eval"]
    event_id: str
    study_area_id: str
    run_id: str
    area_path: Path
    target_crs: str
    assets_path: Path
    pre_event_id: str | None
    post_satellite_id: str | None
    damage_result_path: Path | None
    ortho_asset_path: Path | None
    orthomosaic_request: OrthomosaicRequest | None
    buildings_path: Path | None
    roads_path: Path | None
    rescue_points_path: Path | None
    population_path: Path | None
    review_path: Path | None
    as_of: datetime
    model_manifest_path: Path | None
    allow_cross_sensor_inference: bool
    unknown_policy: Literal["exclude", "penalize"]
    project_root: Path
    check_points_path: Path | None = None


@dataclass(frozen=True)
class _Stage4Backend:
    build_orthomosaic: Callable
    register_ortho: Callable
    check_ortho: Callable
    measure_aoi_coverage: Callable | None
    create_review_layer: Callable
    ingest_review: Callable
    qa_review: Callable
    join_uav_review: Callable
    build_road_graph: Callable
    update_road_states: Callable
    plan_routes: Callable
    rank_priority_areas: Callable
    compare_decisions: Callable | None
    rescue_ids: Callable
    check_applicability: Callable
    predict_damage: Callable
    predict_uav: Callable
    validate_raster_pair: Callable


def load_stage4_config(path: Path, project_root: Path) -> Stage4Config:
    """Parse and validate stage4_request.json without creating run outputs."""

    config_path = Path(path).resolve()
    root = Path(project_root).resolve()
    if not root.is_dir():
        raise ValueError("project_root must name an existing directory")
    if not config_path.is_file():
        raise ValueError(f"config path 不存在：{config_path}")
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"config 不是可读取的 UTF-8 JSON：{exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("config 最外层必须是对象")
    missing = sorted(_CONFIG_KEYS - set(payload))
    extra = sorted(set(payload) - _CONFIG_KEYS - {"check_points_path"})
    if missing or extra:
        fields = [f"missing:{key}" for key in missing] + [f"unknown:{key}" for key in extra]
        raise ValueError("config 字段错误：" + ", ".join(fields))
    if payload["config_version"] != CONFIG_VERSION:
        raise ValueError("config_version 必须为 stage4-proposal-1.1")

    mode = _choice(payload, "mode", MODES)
    for key in ("event_id", "study_area_id", "run_id", "target_crs"):
        _identifier(payload, key, allow_colon=key == "target_crs")
    event_id = payload["event_id"]
    study_area_id = payload["study_area_id"]
    run_id = payload["run_id"]
    target_crs = payload["target_crs"]
    _validate_metric_crs(target_crs)
    as_of = _datetime(payload, "as_of")
    allow_cross = payload["allow_cross_sensor_inference"]
    if not isinstance(allow_cross, bool):
        raise ValueError("allow_cross_sensor_inference 必须是布尔值")
    unknown_policy = _choice(payload, "unknown_policy", {"exclude", "penalize"})

    area_path = _input_path(payload["area_path"], "area_path", root, kind="file")
    assets_path = _input_path(payload["assets_path"], "assets_path", root, kind="file")
    path_fields = (
        "damage_result_path", "ortho_asset_path", "buildings_path", "roads_path",
        "rescue_points_path", "population_path", "review_path", "model_manifest_path",
    )
    paths = {name: _optional_input_path(payload[name], name, root) for name in path_fields}
    pre_event_id = _optional_id(payload, "pre_event_id")
    post_satellite_id = _optional_id(payload, "post_satellite_id")

    run_dir = root / "outputs" / event_id / "stage4" / run_id
    raw_request = payload["orthomosaic_request"]
    orthomosaic_request = None
    if raw_request is not None:
        try:
            nested_request = {**raw_request, "schema_version": "2.0"}
            orthomosaic_request = from_payload(OrthomosaicRequest, nested_request)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"orthomosaic_request 字段无效：{exc}") from exc
        if orthomosaic_request.event_id != event_id:
            raise ValueError("orthomosaic_request.event_id 与 event_id 不一致")
        if orthomosaic_request.study_area.identifier != study_area_id:
            raise ValueError("orthomosaic_request.study_area.identifier 与 study_area_id 不一致")
        if orthomosaic_request.study_area.coordinate_reference_system != target_crs:
            raise ValueError("orthomosaic_request.study_area CRS 与 target_crs 不一致")
        request_boundary = _input_path(
            raw_request["study_area"]["boundary"], "orthomosaic_request.study_area.boundary", root, kind="file"
        )
        if request_boundary != area_path:
            raise ValueError("orthomosaic_request.study_area.boundary 与 area_path 不一致")
        image_directory = _input_path(
            raw_request["image_directory"], "orthomosaic_request.image_directory", root, kind="directory"
        )
        gcp = _optional_input_path(
            raw_request["ground_control_points"], "orthomosaic_request.ground_control_points", root
        )
        output_dir = _relative_path(raw_request["output_dir"], "orthomosaic_request.output_dir", root)
        try:
            output_dir.relative_to(run_dir)
        except ValueError as exc:
            raise ValueError("orthomosaic_request.output_dir 必须位于本次 run_id 输出目录内") from exc
        orthomosaic_request = replace(
            orthomosaic_request,
            study_area=replace(orthomosaic_request.study_area, boundary=str(request_boundary)),
            image_directory=image_directory,
            ground_control_points=gcp,
            output_dir=output_dir,
        )

    config = Stage4Config(
        config_version=CONFIG_VERSION,
        mode=mode,  # type: ignore[arg-type]
        event_id=event_id,
        study_area_id=study_area_id,
        run_id=run_id,
        area_path=area_path,
        target_crs=target_crs,
        assets_path=assets_path,
        pre_event_id=pre_event_id,
        post_satellite_id=post_satellite_id,
        damage_result_path=paths["damage_result_path"],
        ortho_asset_path=paths["ortho_asset_path"],
        orthomosaic_request=orthomosaic_request,
        buildings_path=paths["buildings_path"],
        roads_path=paths["roads_path"],
        rescue_points_path=paths["rescue_points_path"],
        population_path=paths["population_path"],
        review_path=paths["review_path"],
        as_of=as_of,
        model_manifest_path=paths["model_manifest_path"],
        allow_cross_sensor_inference=allow_cross,
        unknown_policy=unknown_policy,  # type: ignore[arg-type]
        project_root=root,
        check_points_path=_optional_input_path(payload.get("check_points_path"), "check_points_path", root),
    )
    if config.check_points_path is not None and (config.ortho_asset_path is None or
                                                config.check_points_path.suffix.lower() != ".csv"):
        raise ValueError("check_points_path 仅用于已登记正射的独立检查点 CSV")
    _validate_mode_fields(config, payload)
    _validate_catalog(config)
    if config.review_path is not None and config.buildings_path is None:
        raise ValueError("review_path 需要 buildings_path；仅有影像时只能生成只读预览")
    return config


def run_stage4(
    config: Stage4Config, *, on_step: Callable[[str, str], None] | None = None,
) -> PipelineRunResult:
    """Run one Stage 4 request and write its isolated summary and run manifest."""

    return _run_stage4(config, _default_backend(), on_step=on_step)


def assemble_decision(
    routes: RouteResult,
    priority: PriorityResult,
    road_network: Path,
    rescue_points: Path,
    output_dir: Path,
) -> DecisionResult:
    """Assemble one comparable before/after DecisionResult without changing R3 outputs."""

    validate_contract(routes)
    validate_contract(priority)
    if routes.meta.event_id != priority.meta.event_id:
        raise ValueError("routes 与 priority 的事件的 event_id 不一致")
    if routes.meta.study_area_id != priority.meta.study_area_id:
        raise ValueError("routes 与 priority 的 study_area_id 不一致")
    for path, field in ((routes.routes_path, "routes.routes_path"),
                        (priority.priority_areas_path, "priority.priority_areas_path"),
                        (Path(road_network), "road_network"), (Path(rescue_points), "rescue_points")):
        if not Path(path).is_file():
            raise ValueError(f"{field} 文件不存在")
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    meta = ResultMeta(
        schema_version="2.0",
        event_id=routes.meta.event_id,
        study_area_id=routes.meta.study_area_id,
        input_asset_ids=tuple(dict.fromkeys((*routes.meta.input_asset_ids, *priority.meta.input_asset_ids))),
        method="c1_stage4_decision_bundle",
        method_version="1.1",
        parameters={
            "route_result": {
                "route_count": routes.route_count,
                "unreachable_pairs": [list(item) for item in routes.unreachable_pairs],
                "uncertain_count": routes.uncertain_count,
                "cost_mode": routes.cost_mode,
                "method_version": routes.meta.method_version,
            },
            "priority_result": {
                "area_count": priority.area_count,
                "score_component_keys": list(priority.score_component_keys),
                "weights_used": priority.weights_used,
                "method_version": priority.meta.method_version,
            },
            "base_inputs": {
                "road_network": {
                    "file": Path(road_network).name,
                    "sha256": _sha256_file(Path(road_network)),
                },
                "rescue_points": {
                    "file": Path(rescue_points).name,
                    "sha256": _sha256_file(Path(rescue_points)),
                },
            },
        },
        created_at=utc_now(),
        warnings=tuple(dict.fromkeys((*routes.meta.warnings, *priority.meta.warnings))),
    )
    metadata_path = output_dir / "decision_metadata.json"
    _write_json(metadata_path, to_payload(meta))
    result = DecisionResult(
        artifacts={
            "routes": Path(routes.routes_path),
            "priority_areas": Path(priority.priority_areas_path),
            "road_network": Path(road_network),
            "rescue_points": Path(rescue_points),
            "metadata": metadata_path,
        },
        meta=meta,
    )
    validate_contract(result)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Remote Image C1 Stage 4 workflow")
    parser.add_argument("--config", required=True, help="stage4_request.json")
    parser.add_argument("--project-root", default=".", help="project root")
    args = parser.parse_args(argv)
    try:
        config = load_stage4_config(Path(args.config), Path(args.project_root))
        result = run_stage4(config)
    except Exception as exc:
        print(json.dumps({"status": "failed", "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 1
    print(json.dumps(to_payload(result), ensure_ascii=False, indent=2))
    return 1 if result.status == "failed" else 0


def _validate_mode_fields(config: Stage4Config, payload: Mapping[str, Any]) -> None:
    if config.mode == "satellite_pair":
        if config.pre_event_id is None or config.post_satellite_id is None:
            raise ValueError("satellite_pair 需要 pre_event_id 和 post_satellite_id")
        if config.pre_event_id == config.post_satellite_id:
            raise ValueError("pre_event_id 与 post_satellite_id 不能相同")
    elif config.mode == "uav_review":
        _exactly_one_ortho(config.mode, config.ortho_asset_path, config.orthomosaic_request)
    elif config.mode == "cross_sensor_eval":
        if config.pre_event_id is None:
            raise ValueError("cross_sensor_eval 需要灾前卫星 pre_event_id")
        _exactly_one_ortho(config.mode, config.ortho_asset_path, config.orthomosaic_request)
        if config.damage_result_path is None and not config.allow_cross_sensor_inference:
            # 合法配置：禁止自动推理时仍可继续纯人工核查。
            pass


def _exactly_one_ortho(mode: str, ortho_asset: Path | None, request: OrthomosaicRequest | None) -> None:
    if (ortho_asset is None) == (request is None):
        raise ValueError(f"{mode} 要求 ortho_asset_path 与 orthomosaic_request 二选一")


def _validate_catalog(config: Stage4Config) -> None:
    payload = json.loads(config.assets_path.read_text(encoding="utf-8"))
    if payload.get("schema_version") != "2.0" or not isinstance(payload.get("assets"), list):
        raise ValueError("assets_path 必须是 schema_version=2.0 且含 assets 列表的台账")
    if payload.get("event_id") != config.event_id:
        raise ValueError("assets_path.event_id 与 config.event_id 不一致或缺失")
    entries: dict[str, dict[str, Any]] = {}
    for index, entry in enumerate(payload["assets"]):
        if not isinstance(entry, dict) or "asset" not in entry or "record" not in entry:
            raise ValueError(f"assets_path.assets[{index}] 缺少 asset/record")
        try:
            validate_payload("RasterAsset", entry["asset"])
            validate_payload("AssetRecord", entry["record"])
        except ValueError as exc:
            raise ValueError(f"assets_path.assets[{index}] 无效：{exc}") from exc
        asset_id = entry["asset"]["asset_id"]
        if asset_id in entries:
            raise ValueError(f"assets_path 包含重复 asset_id：{asset_id}")
        if entry["record"]["asset_id"] != asset_id:
            raise ValueError(f"assets_path.assets[{index}] 的 asset_id 不一致")
        entries[str(asset_id)] = entry

    def require_satellite(asset_id: str | None, field: str) -> None:
        if asset_id is None or asset_id not in entries:
            raise ValueError(f"{field} 未在 assets_path 登记")
        if entries[asset_id]["asset"]["source_type"] != "satellite":
            raise ValueError(f"{field} 必须指向 satellite 来源资产")
        if entries[asset_id]["record"]["status"] != "usable":
            raise ValueError(f"{field} 对应资产状态必须为 usable")

    if config.mode == "satellite_pair":
        require_satellite(config.pre_event_id, "pre_event_id")
        require_satellite(config.post_satellite_id, "post_satellite_id")
        pre = entries[config.pre_event_id]["asset"]
        post = entries[config.post_satellite_id]["asset"]
        try:
            if _parse_datetime(pre["acquired_at"], "pre_event_id.acquired_at") >= _parse_datetime(
                post["acquired_at"], "post_satellite_id.acquired_at"
            ):
                raise ValueError("灾前影像时相必须早于灾后影像")
        except ValueError as exc:
            raise ValueError(f"satellite_pair 时相无效：{exc}") from exc
    elif config.mode == "cross_sensor_eval":
        require_satellite(config.pre_event_id, "pre_event_id")

    if config.ortho_asset_path is not None:
        try:
            asset = from_payload(RasterAsset, json.loads(config.ortho_asset_path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError) as exc:
            raise ValueError(f"ortho_asset_path 不是有效 RasterAsset：{exc}") from exc
        entry = entries.get(asset.asset_id)
        if entry is None:
            raise ValueError("ortho_asset_path 的资产未在 assets_path 登记")
        if entry["record"]["status"] != "usable":
            raise ValueError("ortho_asset_path 对应资产状态必须为 usable")
        if entry["asset"]["source_type"] != asset.source_type:
            raise ValueError("ortho_asset_path 与台账的 source_type 不一致")
        if asset.source_type not in {"uav_orthomosaic", "public_orthomosaic"} and not asset.is_substitute:
            raise ValueError("ortho_asset_path 必须是正射或明确标记为替代影像")
        catalog_asset = from_payload(RasterAsset, entry["asset"])
        asset_path = _resolve_stored_path(asset.path, config.project_root, "ortho_asset.path")
        catalog_path = _resolve_stored_path(catalog_asset.path, config.project_root, "assets.asset.path")
        if asset_path != catalog_path or asset.coordinate_reference_system != catalog_asset.coordinate_reference_system:
            raise ValueError("ortho_asset_path 与台账的路径或 CRS 不一致")
        if asset.acquired_at != catalog_asset.acquired_at or asset.is_substitute != catalog_asset.is_substitute:
            raise ValueError("ortho_asset_path 与台账的时相或替代标记不一致")


def _run_stage4(
    config: Stage4Config, backend: _Stage4Backend, *,
    on_step: Callable[[str, str], None] | None = None,
) -> PipelineRunResult:
    validate_stage4_config(config)
    run_dir = config.project_root / "outputs" / config.event_id / "stage4" / config.run_id
    if run_dir.exists():
        raise ValueError(f"run_id 输出目录已存在，禁止覆盖：{run_dir}")
    run_dir.mkdir(parents=True)
    started_at = utc_now()
    timer = time.perf_counter()
    step_records: list[dict[str, Any]] = []
    artifacts: dict[str, Path] = {}
    reports: dict[str, Path] = {}
    warnings: list[str] = []
    errors: list[dict[str, Any]] = []
    state: dict[str, Any] = {"status": "success", "stopped": False}

    def attempt(name: str, operation: Callable[[], Any], *, required: bool = True) -> Any:
        if state["stopped"]:
            return None
        started = time.perf_counter()
        if on_step is not None:
            on_step(name, "running")
        try:
            value = operation()
            step_records.append({
                "name": name,
                "status": "pass",
                "duration_seconds": round(time.perf_counter() - started, 6),
            })
            if on_step is not None:
                on_step(name, "pass")
            return value
        except Exception as exc:
            error = {"step": name, "type": type(exc).__name__, "message": str(exc)}
            errors.append(error)
            step_records.append({"name": name, "status": "fail", **error,
                                 "duration_seconds": round(time.perf_counter()-started, 6)})
            warnings.append(f"{name} 未完成：{type(exc).__name__}: {exc}")
            if on_step is not None:
                on_step(name, "fail")
            if required:
                state["status"] = "failed"
                state["stopped"] = True
            return None

    try:
        area = StudyArea(config.study_area_id, str(config.area_path), config.target_crs)
        catalog = _read_catalog(config)
        ortho_asset, ortho_bundle, coverage_report = _prepare_orthophoto(
            config, backend, attempt, artifacts, reports, warnings
        )
        damage_result = _prepare_damage(config, backend, attempt, catalog, ortho_asset, artifacts, reports, warnings)
        satellite_post = (
            catalog.get(config.post_satellite_id).asset
            if config.post_satellite_id in catalog else None
        )
        review_asset = ortho_asset or satellite_post

        graph = None
        if config.roads_path is not None and not state["stopped"]:
            spec = NetworkSpec(
                crs=config.target_crs,
                edge_id_field="edge_id",
                direction_field="one_way",
                speed_field="speed_kmh",
                snap_tolerance_m=1.0,
                default_speed_kmh=30.0,
                one_way_values=("1", "true", "True", "yes"),
                blocked_field="status",
            )
            graph = attempt(
                "build_road_graph",
                lambda: backend.build_road_graph(config.roads_path, spec),
                required=False,
            )
            if graph is not None:
                artifacts["road_graph"] = graph.edges_path
                network_report = graph.edges_path.with_name("network_report.json")
                if network_report.is_file():
                    reports["network_report"] = network_report

        review = None
        if review_asset is not None and config.buildings_path is not None and not state["stopped"]:
            review = _prepare_review(config, backend, attempt, review_asset, graph, artifacts, reports, warnings)

        if review is not None and graph is not None and config.rescue_points_path is not None and not state["stopped"]:
            _prepare_decisions(
                config, backend, attempt, area, review, graph,
                damage_result, artifacts, reports, warnings,
            )
        elif not state["stopped"]:
            warnings.append("未同时具备已通过核查结果、路网与救援点，跳过路线与重点区决策。")

        if not state["stopped"]:
            _write_layer_manifest(config, ortho_asset, artifacts, run_dir)

        finished_at = utc_now()
        final_status = state["status"]
        if final_status != "failed" and warnings:
            final_status = "partial"
        summary_path = run_dir / "summary.json"
        manifest_path = run_dir / "run_manifest.json"
        log_path = run_dir / "run.log"
        public_artifacts = {key: _public_location(path, config.project_root) for key, path in artifacts.items()}
        manifest = {
            "schema_version": "1.0",
            "config_version": CONFIG_VERSION,
            "run_id": config.run_id,
            "event_id": config.event_id,
            "study_area_id": config.study_area_id,
            "mode": config.mode,
            "status": final_status,
            "steps": step_records,
            "parameters": {
                "target_crs": config.target_crs,
                "as_of": config.as_of.isoformat(),
                "unknown_policy": config.unknown_policy,
                "review_sample_n": 180,
                "road_sample_n": 30,
                "seed": 42,
                "snap_tolerance_m": 1.0,
                "default_speed_kmh": 30.0,
                "population_reference": 100.0,
            },
            "input_sha256": _input_hashes(config),
            "artifacts": public_artifacts,
            "warnings": list(dict.fromkeys(warnings)),
            "errors": errors,
        }
        _write_json(manifest_path, manifest)
        _write_json(log_path, {
            "run_id": config.run_id, "status": final_status, "steps": step_records, "errors": errors,
        })
        artifacts["run_manifest"] = manifest_path
        artifacts["run_log"] = log_path
        artifacts["summary"] = summary_path
        reports["run_manifest"] = manifest_path
        public_artifacts = {key: _public_location(path, config.project_root) for key, path in artifacts.items()}
        public_reports = {key: _public_location(path, config.project_root) for key, path in reports.items()}
        result = PipelineRunResult(
            run_id=config.run_id,
            status=final_status,  # type: ignore[arg-type]
            event_id=config.event_id,
            stage="stage2" if config.mode == "satellite_pair" else "stage3",
            artifacts=public_artifacts,  # type: ignore[arg-type]
            reports=public_reports,  # type: ignore[arg-type]
            started_at=started_at,
            finished_at=finished_at,
            warnings=tuple(dict.fromkeys(warnings)),
        )
        _publish_summary(result, summary_path)
        return result
    except Exception as exc:
        errors.append({"step": "run_stage4", "type": type(exc).__name__, "message": str(exc)})
        warnings.append(f"Stage 4 异常终止：{type(exc).__name__}: {exc}")
        finished_at = utc_now()
        manifest_path = run_dir / "run_manifest.json"
        log_path = run_dir / "run.log"
        try:
            _write_json(manifest_path, {
                "schema_version": "1.0", "config_version": CONFIG_VERSION,
                "run_id": config.run_id, "event_id": config.event_id,
                "study_area_id": config.study_area_id, "mode": config.mode,
                "status": "failed", "steps": step_records,
                "input_sha256": _input_hashes(config), "warnings": warnings, "errors": errors,
            })
            _write_json(log_path, {
                "run_id": config.run_id, "status": "failed", "steps": step_records, "errors": errors,
            })
            artifacts["run_manifest"] = manifest_path
            artifacts["run_log"] = log_path
            reports["run_manifest"] = manifest_path
        except OSError:
            pass
        summary_path = run_dir / "summary.json"
        result = PipelineRunResult(
            run_id=config.run_id,
            status="failed",
            event_id=config.event_id,
            stage="stage2" if config.mode == "satellite_pair" else "stage3",
            artifacts={key: _public_location(path, config.project_root) for key, path in artifacts.items()},
            reports={key: _public_location(path, config.project_root) for key, path in reports.items()},
            started_at=started_at,
            finished_at=finished_at,
            warnings=tuple(dict.fromkeys(warnings)),
        )
        _publish_summary(result, summary_path)
        return result


def _publish_summary(result: PipelineRunResult, path: Path) -> None:
    draft = path.with_suffix(".tmp")
    write_run_summary(result, draft)
    draft.replace(path)


def _prepare_orthophoto(config, backend, attempt, artifacts, reports, warnings):
    if config.mode == "satellite_pair":
        return None, None, None
    asset = None
    bundle = None
    if config.ortho_asset_path is not None:
        asset = attempt("load_ortho_asset", lambda: _load_ortho_asset(config), required=True)
    elif config.orthomosaic_request is not None:
        request = config.orthomosaic_request
        flight = attempt(
            "read_flight_metadata", lambda: _flight_metadata(request.image_directory, config), required=True,
        )
        if flight is None:
            return None, None, None
        built = attempt("build_orthomosaic", lambda: backend.build_orthomosaic(request), required=True)
        if built is not None:
            source, license_id, acquired_at = flight
            bundle = attempt(
                "register_ortho",
                lambda: backend.register_ortho(
                    event_id=config.event_id, ortho_path=built.path, study_area=StudyArea(
                        config.study_area_id, str(config.area_path), config.target_crs,
                    ),
                    target_crs=config.target_crs, output_dir=run_output_dir(config, "registered"),
                    source=source, license_id=license_id, source_type="uav_orthomosaic",
                    is_substitute=False, acquired_at=acquired_at,
                    raw_photo_dir=request.image_directory,
                ),
                required=True,
            )
            if bundle is not None:
                asset = bundle.ortho_asset
                _set_catalog_event(bundle.catalog_path, config.event_id)
                for key, path in bundle.artifacts.items():
                    artifacts[f"ortho.{key}"] = Path(path)
                artifacts["ortho"] = asset.path
                artifacts["ortho_quality"] = Path(bundle.artifacts["ortho_clip_report"])
                reports["orthophoto_quality"] = Path(bundle.artifacts["ortho_clip_report"])
                reports["ortho_clip_quality"] = Path(bundle.artifacts["ortho_clip_report"])
    if asset is None:
        return None, bundle, None
    if asset.source_type not in {"uav_orthomosaic", "public_orthomosaic"} and not asset.is_substitute:
        warnings.append("既有正射来源不是无人机/公开正射；仅按替代影像继续。")
    artifact_index = "ortho_tif" if bundle is not None else "orthophoto"
    artifacts[artifact_index] = asset.path
    asset_path = run_output_dir(config) / "orthomosaic_asset.json"
    _write_json(asset_path, _asset_payload(asset, config.project_root))
    artifacts["orthomosaic_asset"] = asset_path
    report = attempt(
        "check_orthomosaic", lambda: backend.check_ortho(asset, config.check_points_path, config.target_crs, 0.8), required=True
    )
    if report is not None:
        report_path = run_output_dir(config) / "ortho_quality.json"
        _write_json(report_path, _report_payload(report, config.project_root))
        artifacts["ortho_quality"] = report_path
        reports["orthophoto_quality"] = report_path
        warnings.extend(report.warnings)
        if report.status == "fail":
            warnings.append("正射质量检查为 fail，停止核查与决策空间步骤。")
            return None, bundle, None
    coverage = None
    if backend.measure_aoi_coverage is None:
        warnings.append("R3 measure_aoi_coverage 尚不可用，研究区内有效覆盖率未计算。")
    else:
        coverage = attempt(
            "measure_aoi_coverage",
            lambda: backend.measure_aoi_coverage(asset, StudyArea(
                config.study_area_id, str(config.area_path), config.target_crs,
            ), config.target_crs, 0.9),
            required=False,
        )
        if coverage is not None:
            coverage_path = run_output_dir(config) / "ortho_coverage.json"
            _write_json(coverage_path, _report_payload(coverage, config.project_root))
            artifacts["ortho_coverage"] = coverage_path
            reports["ortho_coverage"] = coverage_path
            warnings.extend(coverage.warnings)
            if coverage.status == "fail":
                warnings.append("研究区内有效覆盖率未达到阈值，仅可在有效区内继续核查。")
    if asset.is_substitute:
        warnings.append("该正射为替代/合成影像，不代表真实灾区定位或效果。")
    return asset, bundle, coverage


@dataclass(frozen=True)
class _CatalogAsset:
    asset: RasterAsset
    record: AssetRecord


def _prepare_damage(config, backend, attempt, catalog, ortho_asset, artifacts, reports, warnings):
    damage = None
    if config.damage_result_path is not None:
        damage = attempt("load_damage_result", lambda: _load_damage_result(config), required=False)
    if config.mode == "satellite_pair":
        pre = catalog[config.pre_event_id].asset
        post = catalog[config.post_satellite_id].asset
        def validate_pair():
            backend.validate_raster_pair(pre, post)
            return True

        if not attempt("validate_satellite_pair", validate_pair, required=True):
            return None
        for phase, asset in (("pre", pre), ("post", post)):
            path = run_output_dir(config, f"satellite_{phase}.json")
            artifacts[f"satellite_{phase}"] = _write_json(path, _asset_payload(asset, config.project_root))
    if damage is not None:
        _record_damage(damage, config, artifacts)
        return damage

    if config.mode == "satellite_pair":
        if config.model_manifest_path is None:
            warnings.append("satellite_pair 未提供模型清单或既有 DamageResult，仅完成输入与复核边界。")
            return None
        manifest = attempt(
            "load_model_manifest",
            lambda: load_model_manifest(
                config.model_manifest_path, project_root=config.project_root
            ),
            required=False,
        )
        if manifest is None:
            return None
        request = DamageRequest(
            event_id=config.event_id,
            study_area=StudyArea(config.study_area_id, str(config.area_path), config.target_crs),
            post_event=post,
            pre_event=pre,
            building_footprints=config.buildings_path,
            model_name=manifest.model_name,
            model_version=manifest.model_version,
            task=manifest.task,
        )
        damage = attempt(
            "predict_satellite",
            lambda: backend.predict_damage(request, manifest.inference_defaults),
            required=False,
        )
        if damage is not None:
            damage = _checked_damage(damage, config)
            _record_damage(damage, config, artifacts)
        return damage

    if config.mode == "cross_sensor_eval" and damage is None:
        if not config.allow_cross_sensor_inference:
            warnings.append("跨源自动推理未获显式授权；仅允许人工核查。")
        elif config.model_manifest_path is None:
            warnings.append("cross_sensor_eval 没有模型清单；关闭自动推理并保留人工核查路径。")
        else:
            manifest = attempt(
                "load_model_manifest",
                lambda: load_model_manifest(config.model_manifest_path, project_root=config.project_root),
                required=False,
            )
            if manifest is not None:
                report_valid = attempt(
                    "validate_cross_sensor_evaluation",
                    lambda: _validate_cross_sensor_evaluation(manifest),
                    required=False,
                )
                applicability = attempt(
                    "check_applicability",
                    lambda: backend.check_applicability(manifest, ortho_asset),
                    required=False,
                ) if report_valid else None
                if applicability is not None:
                    location = run_output_dir(config, "applicability.json")
                    reports["applicability"] = _write_json(location, _report_payload(applicability, config.project_root))
                    warnings.extend(applicability.warnings)
                    if applicability.applicability == "applicable" and applicability.status != "fail":
                        pre = catalog[config.pre_event_id].asset
                        request = DamageRequest(
                            event_id=config.event_id,
                            study_area=StudyArea(config.study_area_id, str(config.area_path), config.target_crs),
                            post_event=ortho_asset,
                            pre_event=pre,
                            building_footprints=config.buildings_path,
                            model_name=manifest.model_name,
                            model_version=manifest.model_version,
                            task=manifest.task,
                        )
                        damage = attempt(
                            "predict_cross_sensor",
                            lambda: backend.predict_uav(
                                request, manifest.inference_defaults,
                                manifest=manifest, project_root=config.project_root,
                            ),
                            required=False,
                        )
                        if damage is not None:
                            damage = _checked_damage(damage, config)
                            _record_damage(damage, config, artifacts)
                    else:
                        warnings.append("模型对当前跨源影像不可应用；未调用预测器，继续人工核查。")
    return damage


def _prepare_review(config, backend, attempt, review_asset, graph, artifacts, reports, warnings):
    review_roads = graph.edges_path if graph is not None else config.roads_path
    if config.review_path is None:
        template_path = run_output_dir(config) / "review_template.csv"
        template = attempt(
            "create_review_layer",
            lambda: backend.create_review_layer(
                review_asset, config.buildings_path, review_roads,
                ReviewSpec(config.event_id, min(config.as_of, utc_now())), template_path,
            ),
            required=False,
        )
        if template is not None:
            artifacts["review_template"] = Path(template.template_path)
            manifest = Path(template.template_path).with_suffix(".manifest.json")
            if manifest.is_file():
                payload = json.loads(manifest.read_text(encoding="utf-8"))
                if payload.get("study_area_id") == "unknown":
                    payload["study_area_id"] = config.study_area_id
                payload["orthophoto"] = _asset_payload(review_asset, config.project_root)
                _write_json(manifest, payload)
                artifacts["review_template_manifest"] = manifest
            warnings.append("仅生成待核查模板，没有人工结论；不得将空白模板用于道路更新。")
        return None

    original_comparison = config.review_path.with_name("review_comparison.json")
    if original_comparison.is_file():
        artifacts["review_comparison.original"] = original_comparison
        warnings.append("保留原始 review_comparison.json；该记录不直接冒充标准 DecisionComparison。")

    if not attempt(
        "validate_review_manifest",
        lambda: _validate_review_manifest(config, review_asset),
        required=False,
    ):
        warnings.append("核查文件缺少匹配的模板 manifest，停止导入与关联。")
        return None
    reviewer_id = attempt("read_reviewer", lambda: _single_reviewer(config), required=False)
    if reviewer_id is None:
        warnings.append("核查表缺少单一 reviewer_id；请补齐后使用新 run_id 重跑。")
        return None
    def ingest():
        source = _snapshot_review_input(config, review_asset)
        return backend.ingest_review(source, config.event_id, reviewer_id)

    raw = attempt("ingest_review", ingest, required=False)
    if raw is None:
        return None
    qa = attempt(
        "qa_review",
        lambda: backend.qa_review(raw, review_asset, config.buildings_path, review_roads, 1.0),
        required=False,
    )
    if qa is None:
        return None
    warnings.extend(qa.warnings)
    qa_path = Path(raw.artifacts["review_table"]).with_name("review_qa.json")
    if qa_path.is_file():
        reports["review_qa"] = qa_path
    if qa.status == "fail":
        warnings.append("人工核查 QA 为 fail，停止道路更新与决策。")
        return None
    joined = attempt(
        "join_uav_review",
        lambda: backend.join_uav_review(
            config.buildings_path, review_roads, raw, 1.0, run_output_dir(config, "review"),
        ),
        required=False,
    )
    if joined is None:
        return None
    if joined.meta.event_id != config.event_id or joined.meta.study_area_id != config.study_area_id:
        warnings.append("人工核查结果的事件或研究区与任务配置不一致，停止道路更新。")
        return None
    descriptor = to_payload(joined)
    descriptor["artifacts"] = {key: _public_location(path, config.project_root)
                               for key, path in joined.artifacts.items()}
    artifacts["review_descriptor"] = _write_json(run_output_dir(config, "review_result.json"), descriptor)
    for key, path in joined.artifacts.items():
        artifacts[f"review.{key}"] = Path(path)
        if key in {"review_result", "review_layer"}:
            artifacts["review_result"] = Path(path)
        if key == "road_state_updates":
            artifacts["review.road_state_updates"] = Path(path)
        if key == "review_qa":
            reports["review_qa"] = Path(path)
    return joined


def _prepare_decisions(config, backend, attempt, area, review, graph, damage, artifacts, reports, warnings):
    ids = attempt(
        "list_rescue_points",
        lambda: backend.rescue_ids(config.rescue_points_path, config.target_crs),
        required=False,
    )
    if not ids:
        warnings.append("无法读取救援点起点/目标，跳过路线和重点区。")
        return
    starts, goals = ids
    if not starts or not goals:
        warnings.append("救援点缺少 rescue_base 或 target，跳过路线和重点区。")
        return
    route_options = RouteOptions(
        start_ids=starts, goal_ids=goals, as_of=config.as_of,
        unknown_policy=config.unknown_policy,
    )
    priority_spec = PrioritySpec(crs=config.target_crs, population_reference=100.0)
    damage_results = (damage,) if damage is not None else ()
    before_request = DecisionRequest(
        event_id=config.event_id, study_area=area, road_network=graph.edges_path,
        rescue_points=config.rescue_points_path, route_options=route_options,
        priority_spec=priority_spec, damage_results=damage_results,
        population_grid=config.population_path,
    )
    before = attempt("before_decision", lambda: _decision_bundle(
        before_request, backend, run_output_dir(config, "before"),
    ), required=False)
    if before is None:
        return
    before_decision, _before_routes, _before_priority = before
    _record_decision("before", before_decision, config, artifacts)

    update = attempt(
        "update_road_states",
        lambda: backend.update_road_states(
            graph.edges_path, review, config.as_of, run_output_dir(config, "effective_road_states.gpkg"),
        ),
        required=False,
    )
    if update is not None:
        artifacts["road_state_update.effective_road_states"] = update.effective_states_path
        artifacts["road_state_update.changes"] = update.changes_path
        report_path = run_output_dir(config) / "road_state_report.json"
        _write_json(report_path, _report_payload(update.report, config.project_root))
        reports["road_state_update.report"] = report_path
        warnings.extend(update.report.warnings)
        if update.accepted_count == 0:
            warnings.append("没有有效道路状态更新；after 使用原道路状态，未验证更新收益。")
        if update.rejected_count:
            warnings.append(f"道路状态更新拒绝 {update.rejected_count} 条记录。")
        after_network = update.effective_states_path
    else:
        warnings.append("道路状态更新不可用，after 保持原路网且不声称核查收益。")
        after_network = graph.edges_path
    after_request = replace(
        before_request, road_network=after_network, review_result=review,
    )
    after = attempt("after_decision", lambda: _decision_bundle(
        after_request, backend, run_output_dir(config, "after"),
    ), required=False)
    if after is None:
        return
    after_decision, _after_routes, _after_priority = after
    _record_decision("after", after_decision, config, artifacts)

    if backend.compare_decisions is None:
        warnings.append("R3 compare_decisions 尚不可用；保留 before/after，但未生成归因比较。")
    elif backend.compare_decisions is not None:
        comparison = attempt(
            "compare_decisions",
            lambda: backend.compare_decisions(
                before_decision, after_decision, route_options, route_options,
            ),
            required=False,
        )
        if comparison is not None:
            validate_contract(comparison)
            comparison_path = run_output_dir(config) / "decision_comparison.json"
            _write_json(comparison_path, _comparison_payload(comparison, config.project_root))
            artifacts["decision_comparison"] = comparison_path
            warnings.extend(comparison.warnings)
            if not comparison.inputs_and_parameters_match:
                warnings.append("decision_comparison 标记 before/after 输入或参数不一致，禁止归因。")


def _decision_bundle(request, backend, output_dir):
    routes = backend.plan_routes(request)
    priority = backend.rank_priority_areas(request, routes)
    decision = assemble_decision(
        routes, priority, Path(request.road_network), Path(request.rescue_points), Path(output_dir),
    )
    return decision, routes, priority


def _default_backend() -> _Stage4Backend:
    from remote_image.modules.damage.interfaces import check_applicability, predict, predict_uav
    from remote_image.modules.data.ortho import register_stage3_ortho
    from remote_image.modules.decision.interfaces import (
        build_road_graph, plan_routes, rank_priority_areas, update_road_states,
    )
    from remote_image.modules.flood.interfaces import (
        create_review_layer, ingest_review, join_uav_review, qa_review,
    )
    from remote_image.modules.uav.interfaces import build_orthomosaic, check_orthomosaic

    measure_aoi_coverage = _optional_callable("remote_image.modules.uav.stage4", "measure_aoi_coverage")
    compare_decisions = _optional_callable("remote_image.modules.decision.stage4", "compare_decisions")
    return _Stage4Backend(
        build_orthomosaic=build_orthomosaic,
        register_ortho=register_stage3_ortho,
        check_ortho=check_orthomosaic,
        measure_aoi_coverage=measure_aoi_coverage,
        create_review_layer=create_review_layer,
        ingest_review=ingest_review,
        qa_review=qa_review,
        join_uav_review=join_uav_review,
        build_road_graph=build_road_graph,
        update_road_states=update_road_states,
        plan_routes=plan_routes,
        rank_priority_areas=rank_priority_areas,
        compare_decisions=compare_decisions,
        rescue_ids=_default_rescue_ids,
        check_applicability=check_applicability,
        predict_damage=predict,
        predict_uav=predict_uav,
        validate_raster_pair=_default_validate_raster_pair,
    )


def _optional_callable(module_name: str, function_name: str):
    try:
        module = __import__(module_name, fromlist=[function_name])
    except (ImportError, ModuleNotFoundError):
        return None
    value = getattr(module, function_name, None)
    return value if callable(value) else None


def _default_rescue_ids(path: Path, target_crs: str):
    import geopandas as gpd

    frame = gpd.read_file(path)
    if frame.crs is None:
        raise ValueError("救援点缺少 CRS")
    frame = frame.to_crs(target_crs)
    if frame.point_id.isna().any() or frame.point_id.astype(str).duplicated().any():
        raise ValueError("救援点 point_id 必须非空且唯一")
    starts = tuple(frame.loc[frame.point_type == "rescue_base", "point_id"].astype(str))
    goals = tuple(frame.loc[frame.point_type == "target", "point_id"].astype(str))
    return starts, goals


def _default_validate_raster_pair(pre: RasterAsset, post: RasterAsset) -> None:
    import rasterio

    with rasterio.open(pre.path) as left, rasterio.open(post.path) as right:
        if left.crs is None or right.crs is None or left.crs != right.crs:
            raise ValueError("卫星双时相影像必须具有相同 CRS")
        if left.transform != right.transform or left.width != right.width or left.height != right.height:
            raise ValueError("卫星双时相影像必须位于相同像元网格")


def validate_stage4_config(config: Stage4Config) -> None:
    """Revalidate a programmatically constructed Stage4Config."""

    if config.config_version != CONFIG_VERSION or config.mode not in MODES:
        raise ValueError("Stage4Config 版本或 mode 无效")
    for field in ("event_id", "study_area_id", "run_id", "target_crs"):
        value = getattr(config, field)
        if not isinstance(value, str) or not value or not _ID.fullmatch(value.replace(":", "")):
            raise ValueError(f"Stage4Config.{field} 无效")
    if config.as_of.tzinfo is None or config.as_of.utcoffset() is None:
        raise ValueError("Stage4Config.as_of 必须带时区")
    _validate_metric_crs(config.target_crs)
    if config.unknown_policy not in {"exclude", "penalize"}:
        raise ValueError("Stage4Config.unknown_policy 无效")
    root = config.project_root.resolve()
    for field in ("area_path", "assets_path", "buildings_path", "roads_path", "rescue_points_path",
                  "population_path", "review_path", "model_manifest_path", "damage_result_path"):
        value = getattr(config, field)
        if value is None:
            continue
        path = Path(value).resolve()
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"Stage4Config.{field} 必须位于项目内") from exc
        if not path.is_file():
            raise ValueError(f"Stage4Config.{field} 文件不存在")
    if config.mode == "satellite_pair" and (not config.pre_event_id or not config.post_satellite_id):
        raise ValueError("satellite_pair 缺少卫星资产 ID")
    if config.mode in {"uav_review", "cross_sensor_eval"}:
        if config.mode == "cross_sensor_eval" and not config.pre_event_id:
            raise ValueError("cross_sensor_eval 缺少 pre_event_id")
        _exactly_one_ortho(config.mode, config.ortho_asset_path, config.orthomosaic_request)
    if config.review_path is not None and config.buildings_path is None:
        raise ValueError("review_path 需要 buildings_path")
    _validate_catalog(config)


def _read_catalog(config: Stage4Config) -> dict[str, _CatalogAsset]:
    payload = json.loads(config.assets_path.read_text(encoding="utf-8"))
    result: dict[str, _CatalogAsset] = {}
    for entry in payload["assets"]:
        asset = from_payload(RasterAsset, entry["asset"])
        asset = replace(
            asset,
            path=_resolve_stored_path(asset.path, config.project_root, "asset.path"),
            footprint=_optional_stored_path(asset.footprint, config.project_root, "asset.footprint"),
        )
        record = from_payload(AssetRecord, entry["record"])
        validate_contract(asset)
        validate_contract(record)
        if not asset.path.is_file():
            raise FileNotFoundError(f"台账资产文件不存在：{asset.asset_id}={asset.path}")
        if asset.footprint is not None and not asset.footprint.is_file():
            raise FileNotFoundError(f"台账资产范围不存在：{asset.asset_id}={asset.footprint}")
        if record.sha256 is not None:
            actual = _sha256_file(asset.path)
            if actual.lower() != record.sha256.lower():
                raise ValueError(f"台账资产 SHA-256 不一致：{asset.asset_id}")
        result[asset.asset_id] = _CatalogAsset(asset, record)
    return result


def _load_ortho_asset(config: Stage4Config) -> RasterAsset:
    payload = json.loads(config.ortho_asset_path.read_text(encoding="utf-8"))
    asset = from_payload(RasterAsset, payload)
    asset = replace(
        asset,
        path=_resolve_stored_path(asset.path, config.project_root, "ortho_asset.path"),
        footprint=_optional_stored_path(asset.footprint, config.project_root, "ortho_asset.footprint"),
    )
    validate_contract(asset)
    if not asset.path.is_file():
        raise FileNotFoundError(f"正射影像不存在：{asset.path}")
    if asset.footprint is not None and not asset.footprint.is_file():
        raise FileNotFoundError(f"正射范围文件不存在：{asset.footprint}")
    return asset


def _load_damage_result(config: Stage4Config) -> DamageResult:
    payload = json.loads(config.damage_result_path.read_text(encoding="utf-8"))
    result = from_payload(DamageResult, payload)
    artifacts = {key: _resolve_stored_path(path, config.project_root, f"damage_result.{key}")
                 for key, path in result.artifacts.items()}
    result = replace(result, artifacts=artifacts)
    validate_contract(result)
    for key, path in result.artifacts.items():
        if not path.is_file():
            raise FileNotFoundError(f"DamageResult artifact 不存在：{key}={path}")
    return _checked_damage(result, config)


def _checked_damage(result: DamageResult, config: Stage4Config) -> DamageResult:
    if not isinstance(result, DamageResult):
        raise TypeError("预测器必须返回 DamageResult")
    validate_contract(result)
    if result.meta.event_id != config.event_id or result.meta.study_area_id != config.study_area_id:
        raise ValueError("DamageResult 的 event_id/study_area_id 与配置不一致")
    for key, path in result.artifacts.items():
        if not Path(path).is_file():
            raise FileNotFoundError(f"DamageResult artifact 不存在：{key}={path}")
    return result


def _validate_cross_sensor_evaluation(manifest) -> bool:
    payload = json.loads(Path(manifest.evaluation_path).read_text(encoding="utf-8"))
    validate_payload("EvaluationReport", payload)
    report = from_payload(EvaluationReport, payload)
    if report.status == "fail" or report.split != "test" or not report.spatial_overlap_checked:
        raise ValueError("跨源模型缺少通过的冻结测试评估或空间隔离报告")
    return True


def _choice(payload: Mapping[str, Any], field: str, values: set[str] | frozenset[str]) -> str:
    value = payload[field]
    if not isinstance(value, str) or value not in values:
        raise ValueError(f"{field} 必须是 {sorted(values)} 之一")
    return value


def _identifier(payload: Mapping[str, Any], field: str, *, allow_colon: bool = False) -> str:
    value = payload[field]
    pattern = _ID if not allow_colon else re.compile(r"^[A-Za-z0-9_:-]+$")
    if not isinstance(value, str) or not value or not pattern.fullmatch(value):
        raise ValueError(f"{field} 只允许字母、数字、短横线和下划线")
    return value


def _optional_id(payload: Mapping[str, Any], field: str) -> str | None:
    if payload[field] is None:
        return None
    return _identifier(payload, field)


def _datetime(payload: Mapping[str, Any], field: str) -> datetime:
    return _parse_datetime(payload[field], field)


def _parse_datetime(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} 必须是带时区的 ISO 8601 时间")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} 必须是带时区的 ISO 8601 时间") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field} 必须带时区")
    return parsed


def _input_path(value: Any, field: str, root: Path, *, kind: str) -> Path:
    path = _relative_path(value, field, root)
    if kind == "file" and not path.is_file():
        raise ValueError(f"{field} 文件不存在：{path}")
    if kind == "directory" and not path.is_dir():
        raise ValueError(f"{field} 目录不存在：{path}")
    return path


def _optional_input_path(value: Any, field: str, root: Path) -> Path | None:
    if value is None:
        return None
    return _input_path(value, field, root, kind="file")


def _relative_path(value: Any, field: str, root: Path) -> Path:
    if not isinstance(value, str) or not value.strip() or "\\" in value or ":" in value:
        raise ValueError(f"{field} 必须是项目相对路径")
    pure = PurePosixPath(value)
    if pure.is_absolute() or ".." in pure.parts:
        raise ValueError(f"{field} 禁止绝对路径或路径穿越")
    resolved = (root / Path(*pure.parts)).resolve()
    try:
        resolved.relative_to(root.resolve())
    except ValueError as exc:
        raise ValueError(f"{field} 逃出项目根目录") from exc
    return resolved


def _resolve_stored_path(value: Path, root: Path, field: str) -> Path:
    path = Path(value)
    if path.is_absolute():
        resolved = path.resolve()
    else:
        resolved = (root / path).resolve()
    try:
        resolved.relative_to(root.resolve())
    except ValueError as exc:
        raise ValueError(f"{field} 必须位于项目根目录内") from exc
    return resolved


def _optional_stored_path(value: Path | None, root: Path, field: str) -> Path | None:
    return None if value is None else _resolve_stored_path(value, root, field)


def run_output_dir(config: Stage4Config, child: str | None = None) -> Path:
    result = config.project_root / "outputs" / config.event_id / "stage4" / config.run_id
    return result / child if child else result


def _public_location(path: Path | str, root: Path) -> str:
    raw = str(path)
    if raw.startswith(("file://", "http://", "https://")):
        return raw
    resolved = Path(path).expanduser().resolve()
    try:
        return resolved.relative_to(root.resolve()).as_posix()
    except ValueError:
        return resolved.as_uri()


def _write_json(path: Path, payload: Mapping[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _asset_payload(asset: RasterAsset, root: Path) -> dict[str, Any]:
    payload = to_payload(asset)
    payload["path"] = _public_location(asset.path, root)
    payload["footprint"] = _public_location(asset.footprint, root) if asset.footprint else None
    return payload


def _report_payload(report, root: Path) -> dict[str, Any]:
    payload = to_payload(report)
    payload["artifacts"] = {
        key: _public_location(value, root) for key, value in payload.get("artifacts", {}).items()
    }
    return payload


def _damage_payload(result: DamageResult, root: Path) -> dict[str, Any]:
    payload = to_payload(result)
    payload["artifacts"] = {
        key: _public_location(value, root) for key, value in payload["artifacts"].items()
    }
    return payload


def _decision_payload(result: DecisionResult, root: Path) -> dict[str, Any]:
    payload = to_payload(result)
    payload["artifacts"] = {
        key: _public_location(value, root) for key, value in payload["artifacts"].items()
    }
    return payload


def _comparison_payload(result: DecisionComparison, root: Path) -> dict[str, Any]:
    payload = to_payload(result)
    for phase in ("before", "after"):
        payload[phase]["decision_result_path"] = _public_location(
            payload[phase]["decision_result_path"], root
        )
    return payload


def _record_damage(result: DamageResult, config: Stage4Config, artifacts: dict[str, Path]) -> None:
    for key, path in result.artifacts.items():
        artifacts[f"damage.{key}"] = Path(path)
    path = run_output_dir(config, "damage_result.json")
    _write_json(path, _damage_payload(result, config.project_root))
    artifacts["damage_result"] = path


def _record_decision(phase: str, result: DecisionResult, config: Stage4Config, artifacts: dict[str, Path]) -> None:
    descriptor = run_output_dir(config, f"{phase}/decision_result.json")
    _write_json(descriptor, _decision_payload(result, config.project_root))
    artifacts[f"{phase}_decision"] = descriptor
    for key, path in result.artifacts.items():
        artifacts[f"{phase}_{key}"] = Path(path)


def _write_layer_manifest(
    config: Stage4Config,
    ortho: RasterAsset | None,
    artifacts: Mapping[str, Path],
    run_dir: Path,
) -> None:
    layers: list[MapLayerSpec] = []
    if ortho is not None:
        layers.append(MapLayerSpec(
            "orthophoto", config.event_id, "raster", ortho.path, config.target_crs,
            (ortho.asset_id,), "重点区正射",
        ))
    layers.append(MapLayerSpec(
        "study_area", config.event_id, "vector", config.area_path,
        "EPSG:4326", (), "研究区边界", {"color": "#64748b"},
    ))
    if config.buildings_path is not None:
        layers.append(MapLayerSpec(
            "building_footprints", config.event_id, "vector", config.buildings_path,
            "EPSG:4326", (), "灾前建筑轮廓", {"color": "#d97706"},
        ))
    definitions = (
        ("review_result", "review_result", "vector", "人工核查结果"),
        ("road_state_update.effective_road_states", "effective_road_states", "vector", "核查后道路状态"),
        ("before_routes", "before_routes", "vector", "核查前候选路线"),
        ("before_priority_areas", "before_priority_areas", "vector", "核查前重点区"),
        ("after_routes", "after_routes", "vector", "核查后候选路线"),
        ("after_priority_areas", "after_priority_areas", "vector", "核查后重点区"),
        ("road_graph", "road_graph", "vector", "路网边"),
    )
    for artifact_key, layer_id, kind, title in definitions:
        path = artifacts.get(artifact_key)
        if path is not None and path.is_file():
            layers.append(MapLayerSpec(
                layer_id, config.event_id, kind, path, config.target_crs, (), title,
            ))
    if config.rescue_points_path is not None:
        layers.append(MapLayerSpec(
            "rescue_points", config.event_id, "vector", config.rescue_points_path,
            config.target_crs, (), "救援点与目标",
        ))
    manifest = LayerManifest(event_id=config.event_id, layers=tuple(layers))
    validate_contract(manifest)
    payload = to_payload(manifest)
    for layer in payload["layers"]:
        layer["path"] = _public_location(layer["path"], config.project_root)
    path = run_dir / "layer_manifest.json"
    _write_json(path, payload)
    artifacts["layer_manifest"] = path


def _flight_metadata(image_directory: Path, config: Stage4Config) -> tuple[str, str, datetime]:
    path = image_directory / "flight.csv"
    if not path.is_file():
        raise ValueError("原片模式需要 image_directory/flight.csv 补齐来源、许可和采集时间")
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        required = {"event_id", "study_area_id", "included", "captured_at", "source", "license_id"}
        if reader.fieldnames is None or not required <= set(reader.fieldnames):
            raise ValueError(f"flight.csv 缺少字段：{sorted(required - set(reader.fieldnames or []))}")
        rows = [row for row in reader if str(row.get("included", "")).strip().lower() in {"1", "true", "yes", "y"}]
    if not rows:
        raise ValueError("flight.csv 没有 included=true 的航片")
    if any(row["event_id"].strip() != config.event_id for row in rows):
        raise ValueError("flight.csv 混入其他 event_id")
    if any(row["study_area_id"].strip() != config.study_area_id for row in rows):
        raise ValueError("flight.csv 混入其他 study_area_id")
    sources = {row["source"].strip() for row in rows if row["source"].strip()}
    licenses = {row["license_id"].strip() for row in rows if row["license_id"].strip()}
    if len(sources) != 1 or len(licenses) != 1:
        raise ValueError("flight.csv 必须提供唯一的 source 和 license_id")
    times = [_parse_datetime(row["captured_at"].strip(), "flight.csv.captured_at") for row in rows]
    return next(iter(sources)), next(iter(licenses)), max(times)


def _set_catalog_event(path: Path, event_id: str) -> None:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    payload["event_id"] = event_id
    _write_json(Path(path), payload)


def _single_reviewer(config: Stage4Config) -> str:
    with config.review_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None or "reviewer_id" not in reader.fieldnames:
            raise ValueError("核查表缺少 reviewer_id")
        rows = list(reader)
    reviewers = {str(row.get("reviewer_id", "")).strip() for row in rows if str(row.get("reviewer_id", "")).strip()}
    if len(reviewers) != 1:
        raise ValueError("一份核查表必须且只能填写一个 reviewer_id")
    return next(iter(reviewers))


def _validate_review_manifest(config: Stage4Config, asset: RasterAsset) -> bool:
    manifest_path = config.review_path.with_suffix(".manifest.json")
    if not manifest_path.is_file():
        raise ValueError("核查表缺少同名 .manifest.json")
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    if payload.get("event_id") != config.event_id:
        raise ValueError("核查模板 manifest 的 event_id 不一致")
    if payload.get("study_area_id", config.study_area_id) != config.study_area_id:
        raise ValueError("核查模板 manifest 的 study_area_id 不一致")
    ortho = payload.get("orthophoto")
    if not isinstance(ortho, dict) or ortho.get("asset_id") != asset.asset_id:
        raise ValueError("核查记录使用的正射资产与本次配置不一致")
    return True


def _snapshot_review_input(config: Stage4Config, asset: RasterAsset) -> Path:
    """Keep R2's imported CSV and QA next to this run, isolated from future imports."""
    source = config.review_path
    staged = run_output_dir(config, "review_input/source.csv")
    staged.parent.mkdir(parents=True, exist_ok=True)
    with source.open(encoding="utf-8-sig", newline="") as original:
        reader = csv.DictReader(original)
        with staged.open("w", encoding="utf-8-sig", newline="") as target:
            writer = csv.DictWriter(target, fieldnames=reader.fieldnames)
            writer.writeheader()
            for row in reader:
                uri = row.get("evidence_uri", "").strip()
                if uri and not urlsplit(uri).scheme:
                    evidence = (source.parent / uri).resolve()
                    row["evidence_uri"] = Path(os.path.relpath(evidence, staged.parent)).as_posix()
                writer.writerow(row)
    manifest = json.loads(source.with_suffix(".manifest.json").read_text(encoding="utf-8"))
    manifest["orthophoto"] = to_payload(asset)
    _write_json(staged.with_suffix(".manifest.json"), manifest)
    return staged


def _input_hashes(config: Stage4Config) -> dict[str, str]:
    paths = {
        "area": config.area_path, "assets": config.assets_path, "check_points": config.check_points_path,
        "damage_result": config.damage_result_path, "ortho_asset": config.ortho_asset_path,
        "buildings": config.buildings_path, "roads": config.roads_path,
        "rescue_points": config.rescue_points_path, "population": config.population_path,
        "review": config.review_path, "model_manifest": config.model_manifest_path,
    }
    if config.orthomosaic_request is not None:
        paths["raw_flight_csv"] = config.orthomosaic_request.image_directory / "flight.csv"
        if config.orthomosaic_request.ground_control_points is not None:
            paths["ground_control_points"] = config.orthomosaic_request.ground_control_points
    result = {}
    for name, path in paths.items():
        if path is None or not Path(path).is_file():
            continue
        digest = hashlib.sha256()
        with Path(path).open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        result[name] = digest.hexdigest()
    return result


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_metric_crs(value: str) -> None:
    try:
        from pyproj import CRS
    except ImportError:
        return
    try:
        crs = CRS.from_user_input(value)
    except Exception as exc:
        raise ValueError(f"target_crs 无效：{value}") from exc
    if not crs.is_projected or any(
        abs(axis.unit_conversion_factor - 1.0) > 1e-9 for axis in crs.axis_info
    ):
        raise ValueError("target_crs 必须是米制投影坐标系")


if __name__ == "__main__":
    raise SystemExit(main())
