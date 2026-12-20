"""C1 Stage 3 orchestration for orthophoto, review, and rescue decisions."""
from __future__ import annotations

import argparse
import importlib
import json
import logging
import time
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, is_dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from remote_image.core.config import ConfigError
from remote_image.core.contracts import (
    DecisionComparison,
    DecisionResult,
    LayerManifest,
    OrthomosaicQualityReport,
    PipelineConfig,
    PipelineRunResult,
    RasterAsset,
    ReviewResult,
    RoadStateUpdateResult,
)
from remote_image.core.serialization import from_payload, to_payload
from remote_image.core.validation import (
    ContractValidationError,
    validate_contract,
    validate_payload,
)


LOGGER = logging.getLogger("remote_image.c1.stage3")
REQUIRED_STEPS = (
    "orthophoto",
    "review",
    "before_decision",
    "road_state_update",
    "after_decision",
    "comparison",
)
OPTIONAL_STEPS = ("map",)
STAGE3_STEPS = REQUIRED_STEPS + OPTIONAL_STEPS


@dataclass(frozen=True)
class OrthophotoHandoff:
    """C1 boundary for an orthophoto plus its quality record."""

    asset: RasterAsset
    quality_report: OrthomosaicQualityReport


def load_stage3_config(path: str | Path) -> PipelineConfig:
    """Load a v2 PipelineConfig and resolve local paths from the project root."""

    config_path = Path(path).expanduser().resolve()
    if not config_path.is_file():
        raise ConfigError(f"配置文件不存在：{config_path}")
    payload = _read_config_file(config_path)
    try:
        config = from_payload(PipelineConfig, payload)
    except (ContractValidationError, ValueError, TypeError) as exc:
        raise ConfigError(f"Stage 3 配置不符合 PipelineConfig：{exc}") from exc

    project_root = _find_project_root(config_path)
    boundary = _resolve_local_path(config.study_area.boundary, project_root)
    asset_catalog = _resolve_local_path(config.asset_catalog, project_root)
    output_dir = _resolve_local_path(config.output_dir, project_root)
    if not boundary.is_file():
        raise ConfigError(f"研究区边界文件不存在：{boundary}")
    if not asset_catalog.is_file():
        raise ConfigError(f"资产清单不存在：{asset_catalog}")
    config = replace(
        config,
        study_area=replace(config.study_area, boundary=str(boundary)),
        asset_catalog=asset_catalog,
        output_dir=output_dir,
    )
    _validate_stage3_config(config)
    return config


def run_stage3(config: PipelineConfig) -> PipelineRunResult:
    """Run the fixed Stage 3 chain and write outputs/<event>/stage3/summary.json."""

    try:
        validate_contract(config)
    except ContractValidationError as exc:
        raise ConfigError(f"Stage 3 配置不符合 PipelineConfig：{exc}") from exc
    if config.stage != "stage3":
        raise ContractValidationError("run_stage3 只接受 stage3 配置")
    _validate_stage3_config(config)

    project_root = _find_project_root_for_runtime(config)
    _require_file(config.study_area.boundary, "study_area.boundary", base=project_root)
    _require_file(config.asset_catalog, "asset_catalog", base=project_root)
    output_dir = config.output_dir / config.event_id / "stage3"
    output_dir.mkdir(parents=True, exist_ok=True)
    started_at = datetime.now(timezone.utc)
    timer = time.perf_counter()
    run_id = started_at.strftime("%Y%m%dT%H%M%SZ") + f"_{int(started_at.microsecond / 1000):03d}"

    step_outputs: dict[str, object] = {}
    step_records: list[dict[str, Any]] = []
    artifacts: dict[str, Path] = {}
    reports: dict[str, Path] = {}
    warnings: list[str] = []
    errors: list[dict[str, Any]] = []
    status = "success"

    for role in STAGE3_STEPS:
        step_config = config.module_configs.get(role)
        if step_config is None:
            if role in OPTIONAL_STEPS:
                step_records.append({"name": role, "status": "skipped"})
                continue
            raise ConfigError(f"Stage 3 缺少必需步骤：{role}")
        if step_config.get("enabled", True) is False:
            if role in REQUIRED_STEPS:
                raise ConfigError(f"Stage 3 必需步骤不能禁用：{role}")
            step_records.append({"name": role, "status": "skipped"})
            continue

        step_timer = time.perf_counter()
        try:
            function = _resolve_callable(str(step_config["callable"]))
            context = {
                "config": config,
                "run": {"output_dir": output_dir, "project_root": project_root},
                "step": step_outputs,
            }
            kwargs = _resolve_value(step_config.get("kwargs", {}), context)
            output = function(**kwargs)
            normalized = _validate_step_output(role, output, config, output_dir)
            step_outputs[role] = normalized
            _materialize_step(role, normalized, output_dir, project_root, artifacts, reports)
            warnings.extend(_output_warnings(role, normalized))
            step_records.append({
                "name": role,
                "status": "pass",
                "duration_seconds": round(time.perf_counter() - step_timer, 6),
            })
            LOGGER.info("Stage 3 步骤完成：%s", role)
        except Exception as exc:
            status = "failed"
            error = {
                "step": role,
                "type": type(exc).__name__,
                "message": str(exc),
            }
            errors.append(error)
            step_records.append({
                "name": role,
                "status": "fail",
                "duration_seconds": round(time.perf_counter() - step_timer, 6),
                "type": error["type"],
                "message": error["message"],
            })
            LOGGER.exception("Stage 3 步骤失败：%s", role)
            break

    warnings = list(dict.fromkeys(item for item in warnings if item))
    if status == "success" and warnings:
        status = "partial"
    finished_at = datetime.now(timezone.utc)

    run_report_path = output_dir / "run_report.json"
    summary_path = output_dir / "summary.json"
    run_report = {
        "schema_version": "1.0",
        "report_type": "c1_stage3_run_report",
        "run_id": run_id,
        "event_id": config.event_id,
        "study_area_id": config.study_area.identifier,
        "status": status,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_seconds": round(time.perf_counter() - timer, 6),
        "asset_catalog": config.asset_catalog,
        "output_dir": output_dir,
        "steps": step_records,
        "warnings": warnings,
        "errors": errors,
    }
    _write_json(run_report_path, _jsonable(run_report, project_root))

    artifacts["run_report"] = run_report_path
    artifacts["summary"] = summary_path
    reports["run_report"] = run_report_path
    public_artifacts = {name: _public_location(path, project_root) for name, path in artifacts.items()}
    public_reports = {name: _public_location(path, project_root) for name, path in reports.items()}
    result = PipelineRunResult(
        run_id=run_id,
        status=status,
        event_id=config.event_id,
        stage="stage3",
        artifacts=public_artifacts,
        reports=public_reports,
        started_at=started_at,
        finished_at=finished_at,
        warnings=tuple(warnings),
    )
    write_run_summary(result, summary_path)
    return result


def write_run_summary(result: PipelineRunResult, output_path: str | Path) -> Path:
    """Validate and write the machine-readable PipelineRunResult summary."""

    validate_contract(result)
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(to_payload(result), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Remote Image C1 Stage 3 workflow")
    parser.add_argument("--config", required=True, help="Stage 3 PipelineConfig JSON/YAML path")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s - %(message)s",
    )
    try:
        config = load_stage3_config(args.config)
        result = run_stage3(config)
    except Exception as exc:
        print(json.dumps({"status": "failed", "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 1
    print(json.dumps(to_payload(result), ensure_ascii=False, indent=2))
    return 1 if result.status == "failed" else 0


def _read_config_file(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    suffix = path.suffix.lower()
    if suffix == ".json":
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ConfigError(
                f"JSON 格式错误（第 {exc.lineno} 行，第 {exc.colno} 列）：{exc.msg}"
            ) from exc
    elif suffix in {".yaml", ".yml"}:
        try:
            import yaml
        except ImportError as exc:
            raise ConfigError("读取 YAML 配置需要 PyYAML") from exc
        try:
            payload = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise ConfigError(f"YAML 格式错误：{exc}") from exc
    else:
        raise ConfigError("配置文件格式仅支持 .json、.yaml、.yml")
    if not isinstance(payload, dict):
        raise ConfigError("配置文件最外层必须是对象")
    return payload


def _find_project_root(path: Path) -> Path:
    for parent in path.parents:
        if (parent / "pyproject.toml").is_file():
            return parent
    raise ConfigError("无法从配置文件定位项目根目录（缺少 pyproject.toml）")


def _find_project_root_for_runtime(config: PipelineConfig) -> Path:
    cwd = Path.cwd().resolve()
    if (cwd / "pyproject.toml").is_file():
        return cwd
    asset_catalog = config.asset_catalog.resolve()
    for parent in asset_catalog.parents:
        if (parent / "pyproject.toml").is_file():
            return parent
    return cwd


def _resolve_local_path(value: str | Path, root: Path) -> Path:
    path = Path(value).expanduser()
    return path.resolve() if path.is_absolute() else (root / path).resolve()


def _validate_stage3_config(config: PipelineConfig) -> None:
    if config.stage != "stage3":
        raise ConfigError("Stage 3 配置的 stage 必须为 stage3")
    unknown = set(config.module_configs) - set(STAGE3_STEPS)
    if unknown:
        raise ConfigError("Stage 3 包含未知步骤：" + ", ".join(sorted(unknown)))
    missing = set(REQUIRED_STEPS) - set(config.module_configs)
    if missing:
        raise ConfigError("Stage 3 缺少必需步骤：" + ", ".join(sorted(missing)))
    for role in STAGE3_STEPS:
        step = config.module_configs.get(role)
        if step is None:
            continue
        target = step.get("callable")
        if not isinstance(target, str) or ":" not in target:
            raise ConfigError(f"module_configs.{role}.callable 必须采用 module:function 格式")
        module_name, function_name = target.split(":", 1)
        if not module_name.startswith("remote_image.") or not function_name:
            raise ConfigError(f"module_configs.{role}.callable 只能指向 remote_image 包内函数")
        if not isinstance(step.get("kwargs", {}), Mapping):
            raise ConfigError(f"module_configs.{role}.kwargs 必须是对象")
        if "enabled" in step and not isinstance(step["enabled"], bool):
            raise ConfigError(f"module_configs.{role}.enabled 必须是布尔值")


def _resolve_callable(target: str):
    module_name, function_name = target.split(":", 1)
    module = importlib.import_module(module_name)
    function = getattr(module, function_name, None)
    if not callable(function):
        raise AttributeError(f"模块函数不存在或不可调用：{target}")
    return function


def _resolve_value(value: Any, context: Mapping[str, Any]) -> Any:
    if isinstance(value, str) and value.startswith("$"):
        return _resolve_reference(value, context)
    if isinstance(value, Mapping):
        return {str(key): _resolve_value(item, context) for key, item in value.items()}
    if isinstance(value, list):
        return [_resolve_value(item, context) for item in value]
    if isinstance(value, tuple):
        return tuple(_resolve_value(item, context) for item in value)
    return value


def _resolve_reference(reference: str, context: Mapping[str, Any]) -> Any:
    root, separator, path = reference[1:].partition(".")
    if not separator or root not in context:
        raise ValueError(f"不支持的引用：{reference}")
    current: Any = context[root]
    for part in path.split("."):
        if isinstance(current, Mapping):
            current = current[part]
        else:
            current = getattr(current, part)
    return current


def _validate_step_output(
    role: str,
    output: object,
    config: PipelineConfig,
    output_dir: Path,
) -> object:
    if role == "orthophoto":
        asset = getattr(output, "asset", None)
        quality_report = getattr(output, "quality_report", None)
        if not isinstance(asset, RasterAsset) or not isinstance(quality_report, OrthomosaicQualityReport):
            raise TypeError("orthophoto 必须返回 OrthophotoHandoff")
        validate_contract(asset)
        validate_contract(quality_report)
        asset_path = _require_file(asset.path, "orthophoto.asset.path", base=output_dir)
        footprint = _require_file(asset.footprint, "orthophoto.asset.footprint", base=output_dir) if asset.footprint else None
        quality_paths = _require_artifacts(quality_report.artifacts, (), role, base=output_dir)
        if asset.source_type not in {"uav_orthomosaic", "public_orthomosaic"} and not asset.is_substitute:
            raise ValueError("正射接入必须使用无人机/公开正射，或明确标记 is_substitute=true")
        if quality_report.status == "fail":
            raise ValueError("正射质量报告为 fail")
        return OrthophotoHandoff(
            replace(asset, path=asset_path, footprint=footprint),
            replace(quality_report, artifacts=quality_paths),
        )

    if role == "review":
        if not isinstance(output, ReviewResult):
            raise TypeError("review 必须返回 ReviewResult")
        validate_contract(output)
        _validate_result_meta(output.meta, config)
        paths = _require_artifacts(output.artifacts, ("review_result", "review_qa"), role, base=output_dir)
        _validate_review_qa(paths["review_qa"], output_dir)
        return replace(output, artifacts=paths)

    if role in {"before_decision", "after_decision"}:
        if not isinstance(output, DecisionResult):
            raise TypeError(f"{role} 必须返回 DecisionResult")
        validate_contract(output)
        _validate_result_meta(output.meta, config)
        paths = _require_artifacts(output.artifacts, ("routes", "priority_areas"), role, base=output_dir)
        return replace(output, artifacts=paths)

    if role == "road_state_update":
        if not isinstance(output, RoadStateUpdateResult):
            raise TypeError("road_state_update 必须返回 RoadStateUpdateResult")
        validate_contract(output)
        effective = _require_file(output.effective_states_path, "road_state_update.effective_states_path", base=output_dir)
        changes = _require_file(output.changes_path, "road_state_update.changes_path", base=output_dir)
        report_paths = _require_artifacts(output.report.artifacts, (), role, base=output_dir)
        if output.report.status == "fail":
            raise ValueError("道路状态更新报告为 fail")
        return replace(output, effective_states_path=effective, changes_path=changes,
                       report=replace(output.report, artifacts=report_paths))

    if role == "comparison":
        if not isinstance(output, DecisionComparison):
            raise TypeError("comparison 必须返回 DecisionComparison")
        validate_contract(output)
        if output.event_id != config.event_id:
            raise ValueError("决策比较事件与配置不一致")
        if not output.inputs_and_parameters_match:
            raise ValueError("before/after 的输入或决策参数不一致，禁止比较")
        _require_file(
            output.before.decision_result_path,
            "comparison.before.decision_result_path",
            base=output_dir,
        )
        _require_file(
            output.after.decision_result_path,
            "comparison.after.decision_result_path",
            base=output_dir,
        )
        return output

    if role == "map":
        if not isinstance(output, LayerManifest):
            raise TypeError("map 必须返回 LayerManifest")
        validate_contract(output)
        if output.event_id != config.event_id:
            raise ValueError("图层清单事件与配置不一致")
        layers = tuple(replace(layer, path=_require_file(
            layer.path, f"map.layers.{layer.layer_id}.path", base=output_dir,
        )) for layer in output.layers)
        return replace(output, layers=layers)

    raise ValueError(f"未知 Stage 3 步骤：{role}")


def _validate_result_meta(meta: object, config: PipelineConfig) -> None:
    if getattr(meta, "event_id", None) != config.event_id:
        raise ValueError("步骤结果 event_id 与配置不一致")
    if getattr(meta, "study_area_id", None) != config.study_area.identifier:
        raise ValueError("步骤结果 study_area_id 与配置不一致")


def _require_artifacts(
    artifacts: Mapping[str, Path],
    required: Sequence[str],
    role: str,
    *,
    base: Path | None = None,
) -> dict[str, Path]:
    missing = [name for name in required if name not in artifacts]
    if missing:
        raise ValueError(f"{role} 缺少产物：{', '.join(missing)}")
    return {name: _require_file(path, f"{role}.{name}", base=base) for name, path in artifacts.items()}


def _require_file(path: str | Path, label: str, *, base: Path | None = None) -> Path:
    candidate = Path(path)
    if not candidate.is_absolute() and base is not None:
        candidate = base / candidate
    if not candidate.is_file():
        raise FileNotFoundError(f"{label} 指向的文件不存在：{candidate}")
    return candidate


def _validate_review_qa(path: Path, output_dir: Path) -> None:
    resolved = _require_file(path, "review.review_qa", base=output_dir)
    try:
        payload = json.loads(resolved.read_text(encoding="utf-8"))
        validate_payload("ReviewQAReport", payload)
    except (OSError, json.JSONDecodeError, ContractValidationError, ValueError, TypeError) as exc:
        raise ValueError(f"人工核查 QA 无法验证：{exc}") from exc
    if payload.get("status") == "fail":
        raise ValueError("人工核查 QA 报告为 fail")
    for key, value in payload["artifacts"].items():
        _require_file(value, f"review.review_qa.artifacts.{key}", base=output_dir)


def _materialize_step(
    role: str,
    output: object,
    output_dir: Path,
    project_root: Path,
    artifacts: dict[str, Path],
    reports: dict[str, Path],
) -> None:
    if role == "orthophoto":
        asset = getattr(output, "asset")
        quality_report = getattr(output, "quality_report")
        quality_path = output_dir / "ortho_quality.json"
        payload = to_payload(quality_report)
        payload["artifacts"] = {
            key: _public_location(Path(value), project_root)
            for key, value in payload["artifacts"].items()
        }
        _write_json(quality_path, payload)
        artifacts["orthophoto"] = asset.path
        asset_path = output_dir / "orthomosaic_asset.json"
        asset_payload = to_payload(asset)
        asset_payload["path"] = _public_location(asset.path, project_root)
        if asset.footprint:
            asset_payload["footprint"] = _public_location(asset.footprint, project_root)
        _write_json(asset_path, asset_payload)
        artifacts["orthomosaic_asset"] = asset_path
        artifacts["ortho_quality"] = quality_path
        reports["orthophoto_quality"] = quality_path
        return

    if role == "review":
        review = output
        assert isinstance(review, ReviewResult)
        for key, path in review.artifacts.items():
            artifacts[f"review.{key}"] = Path(path)
        artifacts["review_result"] = _write_spatial_result(output_dir / "review_result.json", review, project_root)
        reports["review_qa"] = Path(review.artifacts["review_qa"])
        return

    if role in {"before_decision", "after_decision"}:
        decision = output
        assert isinstance(decision, DecisionResult)
        for key, path in decision.artifacts.items():
            artifacts[f"{role}.{key}"] = Path(path)
        result_path = output_dir / f"{role}.json"
        artifacts[role] = _write_spatial_result(result_path, decision, project_root)
        return

    if role == "road_state_update":
        update = output
        assert isinstance(update, RoadStateUpdateResult)
        artifacts[f"{role}.effective_road_states"] = update.effective_states_path
        artifacts[f"{role}.changes"] = update.changes_path
        report_path = output_dir / "road_state_report.json"
        payload = to_payload(update.report)
        payload["metrics"]["as_of"] = update.as_of.isoformat()
        payload["artifacts"] = {
            key: _public_location(Path(value), project_root)
            for key, value in payload["artifacts"].items()
        }
        _write_json(report_path, payload)
        reports[f"{role}.report"] = report_path
        return

    if role == "comparison":
        comparison = output
        assert isinstance(comparison, DecisionComparison)
        comparison_path = output_dir / "decision_comparison.json"
        payload = to_payload(comparison)
        for phase in ("before", "after"):
            payload[phase]["decision_result_path"] = _public_location(artifacts[f"{phase}_decision"], project_root)
        _write_json(comparison_path, payload)
        artifacts["decision_comparison"] = comparison_path
        return

    if role == "map":
        manifest = output
        assert isinstance(manifest, LayerManifest)
        manifest_path = output_dir / "layer_manifest.json"
        payload = to_payload(manifest)
        for item in payload["layers"]:
            item["path"] = _public_location(Path(item["path"]), project_root)
        _write_json(manifest_path, payload)
        artifacts["layer_manifest"] = manifest_path
        return


def _write_spatial_result(path: Path, result: ReviewResult | DecisionResult, project_root: Path) -> Path:
    payload = to_payload(result)
    payload["artifacts"] = {key: _public_location(value, project_root) for key, value in result.artifacts.items()}
    return _write_json(path, payload)


def _output_warnings(role: str, output: object) -> list[str]:
    warnings: list[str] = []
    meta = getattr(output, "meta", None)
    if meta is not None:
        warnings.extend(str(item) for item in getattr(meta, "warnings", ()) or ())
    quality_report = getattr(output, "quality_report", None)
    asset = getattr(output, "asset", None)
    if isinstance(quality_report, OrthomosaicQualityReport) and isinstance(asset, RasterAsset):
        warnings.extend(quality_report.warnings)
        if asset.is_substitute:
            warnings.append("正射接入使用替代影像，绝对定位精度与真实性需评审。")
    elif isinstance(output, RoadStateUpdateResult):
        warnings.extend(output.report.warnings)
        if output.accepted_count == 0:
            warnings.append("没有有效道路状态更新；before/after 应相同，未验证道路更新收益。")
        if output.rejected_count:
            warnings.append(f"道路状态更新拒绝 {output.rejected_count} 条记录。")
    elif isinstance(output, DecisionComparison):
        warnings.extend(output.warnings)
    return warnings


def _public_location(path: Path, project_root: Path) -> str:
    resolved = path.expanduser().resolve()
    try:
        return resolved.relative_to(project_root).as_posix()
    except ValueError:
        return resolved.as_uri()


def _jsonable(value: Any, project_root: Path) -> Any:
    if is_dataclass(value):
        return _jsonable(asdict(value), project_root)
    if isinstance(value, Path):
        return _public_location(value, project_root)
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("摘要时间必须含时区")
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item, project_root) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item, project_root) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _write_json(path: Path, payload: Mapping[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


if __name__ == "__main__":
    raise SystemExit(main())
