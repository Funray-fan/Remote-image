"""Stage 3 UAV applicability checks and guarded damage inference.

The Stage 2 model remains the only source of damage predictions. This module
does not infer with a mismatched sensor or silently use substitute imagery as
real disaster validation data.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any, Callable, Iterable

from remote_image.core.contracts import (
    ApplicabilityReport,
    CheckItem,
    DamageRequest,
    DamageResult,
    InferenceOptions,
    ModelManifest,
    RasterAsset,
)
from remote_image.core.serialization import to_payload


UavPredictor = Callable[
    [DamageRequest, InferenceOptions | None],
    DamageResult,
]

_MANIFEST_REGISTRY: dict[tuple[str, str], Any] = {}
_SENSOR_ALIASES = {
    "satellite": {
        "satellite",
        "optical_satellite",
        "satellite_optical",
        "卫星",
        "卫星光学",
    },
    "uav_orthomosaic": {
        "uav",
        "uav_orthomosaic",
        "drone",
        "drone_orthomosaic",
        "无人机",
        "无人机正射",
    },
    "public_orthomosaic": {
        "public_orthomosaic",
        "public_uav_orthomosaic",
        "公开正射",
    },
}


class UavInferenceDisabled(ValueError):
    """Raised before model execution when UAV applicability is not proven."""

    def __init__(self, report: ApplicabilityReport) -> None:
        self.report = report
        super().__init__(
            "UAV model inference is disabled because applicability is "
            f"{report.applicability}: "
            + "; ".join(item.message for item in report.checks if item.status != "pass")
        )


class UavManifestResolutionError(ValueError):
    """Raised when the requested model manifest cannot be identified."""


def register_uav_manifest(manifest: Any) -> None:
    """Register an already validated Stage 2 manifest for two-argument calls."""

    identity = _manifest_identity(manifest)
    _MANIFEST_REGISTRY[identity] = manifest


def check_applicability(
    manifest: Any,
    asset: RasterAsset,
    *,
    now: datetime | None = None,
) -> ApplicabilityReport:
    """Check sensor, bands, resolution and acquisition-time validity.

    ``manifest`` may be the public v2 ``ModelManifest`` or C2's Stage 2 draft
    manifest. Both expose the same ``input_spec`` fields needed for this gate.
    """

    if not isinstance(asset, RasterAsset):
        raise TypeError("asset must be a RasterAsset")
    model_name, model_version = _manifest_identity(manifest)
    spec = getattr(manifest, "input_spec", None)
    if spec is None:
        raise ValueError("manifest has no input_spec")

    checks = (
        _sensor_check(spec, asset),
        _bands_check(spec, asset),
        _resolution_check(spec, asset),
        _temporal_check(asset, now=now),
    )
    status, applicability = _summarize(checks)
    warnings = _warnings(asset, checks)
    metrics: dict[str, Any] = {
        "source_type": asset.source_type,
        "is_substitute": asset.is_substitute,
        "pixel_size_m": asset.pixel_size_m,
        "pixel_size_min_m": float(spec.pixel_size_min_m),
        "pixel_size_max_m": float(spec.pixel_size_max_m),
        "bands": list(asset.bands),
        "acquired_at": asset.acquired_at.isoformat() if asset.acquired_at else None,
        "inference_enabled": applicability == "applicable",
        "failed_checks": [
            item.name for item in checks if item.status == "fail"
        ],
        "unknown_checks": [
            item.name for item in checks if item.status == "warning"
        ],
    }
    return ApplicabilityReport(
        status=status,
        checks=checks,
        metrics=metrics,
        warnings=warnings,
        artifacts={},
        applicability=applicability,
        model_name=model_name,
        model_version=model_version,
        asset_id=asset.asset_id,
    )


def predict_uav(
    request: DamageRequest,
    options: InferenceOptions | None,
    *,
    manifest: Any | None = None,
    predictor: UavPredictor | None = None,
    project_root: str | Path | None = None,
    now: datetime | None = None,
) -> DamageResult:
    """Run Stage 2 inference only after an explicit UAV applicability pass.

    ``manifest`` and ``predictor`` are optional integration hooks. When omitted,
    the manifest is resolved from the C2 registry or ``models/manifests`` and
    prediction is delegated to the registered C1/C2 damage runtime.
    """

    if not isinstance(request, DamageRequest):
        raise TypeError("request must be a DamageRequest")
    resolved_manifest = manifest or _resolve_manifest(
        request,
        project_root=project_root,
    )
    report = _check_request_applicability(
        resolved_manifest,
        request,
        now=now,
    )
    if report.applicability != "applicable":
        raise UavInferenceDisabled(report)

    run_prediction = predictor or _default_predictor()
    result = run_prediction(request, options)
    if not isinstance(result, DamageResult):
        raise TypeError("UAV predictor must return DamageResult")

    report_path = _write_report_beside_metadata(result, report)
    parameters = dict(result.meta.parameters)
    parameters["uav_applicability"] = {
        "asset_id": report.asset_id,
        "applicability": report.applicability,
        "source_type": request.post_event.source_type,
        "is_substitute": request.post_event.is_substitute,
    }
    if report_path is not None:
        parameters["uav_applicability_report"] = str(report_path)
    result_warnings = list(result.meta.warnings)
    if request.post_event.is_substitute:
        result_warnings.append(
            "UAV applicability used a substitute/sample asset; this result "
            "validates the workflow only and does not establish real-disaster accuracy."
        )
    result_warnings.append(
        "UAV inference was enabled only after sensor, band, resolution and "
        "acquisition-time checks passed."
    )
    meta = replace(
        result.meta,
        parameters=parameters,
        warnings=tuple(dict.fromkeys(result_warnings)),
    )
    if report_path is not None:
        metadata_path = result.artifacts.get("metadata")
        if metadata_path is not None:
            metadata_path.write_text(
                json.dumps(to_payload(meta), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
    return replace(result, meta=meta)


def _check_request_applicability(
    manifest: Any,
    request: DamageRequest,
    *,
    now: datetime | None,
) -> ApplicabilityReport:
    report = check_applicability(manifest, request.post_event, now=now)
    extra_checks: list[CheckItem] = []
    spec = getattr(manifest, "input_spec", None)

    if spec is not None and bool(spec.requires_pre_event):
        if request.pre_event is None:
            extra_checks.append(
                CheckItem(
                    name="pre_event_required",
                    status="fail",
                    expected=True,
                    actual=False,
                    message="模型要求灾前影像，但请求未提供 pre_event。",
                )
            )
        else:
            pre_report = check_applicability(manifest, request.pre_event, now=now)
            extra_checks.append(
                CheckItem(
                    name="pre_event_applicability",
                    status=pre_report.status,
                    expected="applicable",
                    actual=pre_report.applicability,
                    message=(
                        "灾前影像通过模型输入适用性检查。"
                        if pre_report.applicability == "applicable"
                        else "灾前影像未通过完整模型输入适用性检查。"
                    ),
                )
            )

    if request.pre_event is not None:
        extra_checks.append(_phase_order_check(request.pre_event, request.post_event))

    if not extra_checks:
        return report
    checks = (*report.checks, *extra_checks)
    status, applicability = _summarize(checks)
    metrics = dict(report.metrics)
    metrics.update(
        {
            "inference_enabled": applicability == "applicable",
            "failed_checks": [
                item.name for item in checks if item.status == "fail"
            ],
            "unknown_checks": [
                item.name for item in checks if item.status == "warning"
            ],
            "has_pre_event": request.pre_event is not None,
        }
    )
    return replace(
        report,
        status=status,
        checks=checks,
        metrics=metrics,
        applicability=applicability,
    )


def _sensor_check(spec: Any, asset: RasterAsset) -> CheckItem:
    expected = tuple(str(value) for value in spec.sensors)
    candidates = {
        _normalize(value)
        for value in (asset.source_type, asset.source)
        if isinstance(value, str) and value.strip()
    }
    allowed = set()
    for sensor in expected:
        normalized = _normalize(sensor)
        allowed.add(normalized)
        allowed.update(_SENSOR_ALIASES.get(normalized, set()))
    matched = sorted(candidates & allowed)
    if matched:
        return CheckItem(
            name="sensor",
            status="pass",
            expected=list(expected),
            actual={
                "source_type": asset.source_type,
                "source": asset.source,
                "matched": matched[0],
            },
            message="影像来源与模型声明的传感器类型匹配。",
        )
    return CheckItem(
        name="sensor",
        status="fail",
        expected=list(expected),
        actual={
            "source_type": asset.source_type,
            "source": asset.source,
        },
        message="影像来源类型不在模型声明的传感器类型中，禁止自动推理。",
    )


def _bands_check(spec: Any, asset: RasterAsset) -> CheckItem:
    expected = tuple(str(value) for value in spec.bands)
    actual = tuple(str(value) for value in asset.bands)
    missing = [
        band
        for band in expected
        if _normalize(band) not in {_normalize(value) for value in actual}
    ]
    return CheckItem(
        name="bands",
        status="fail" if missing else "pass",
        expected=list(expected),
        actual={"bands": list(actual), "missing": missing},
        message=(
            f"影像缺少模型波段：{', '.join(missing)}。"
            if missing
            else "模型要求的波段均已提供。"
        ),
    )


def _resolution_check(spec: Any, asset: RasterAsset) -> CheckItem:
    minimum = float(spec.pixel_size_min_m)
    maximum = float(spec.pixel_size_max_m)
    actual = asset.pixel_size_m
    expected = {"min_m": minimum, "max_m": maximum}
    if actual is None:
        return CheckItem(
            name="pixel_resolution",
            status="warning",
            expected=expected,
            actual=None,
            message="缺少像元分辨率，无法确认模型适用性。",
        )
    value = float(actual)
    if value <= 0 or value != value or value in (float("inf"), float("-inf")):
        return CheckItem(
            name="pixel_resolution",
            status="fail",
            expected=expected,
            actual=value,
            message="像元分辨率无效，禁止自动推理。",
        )
    if minimum <= value <= maximum:
        return CheckItem(
            name="pixel_resolution",
            status="pass",
            expected=expected,
            actual=value,
            message="像元分辨率位于模型输入范围内。",
        )
    return CheckItem(
        name="pixel_resolution",
        status="fail",
        expected=expected,
        actual=value,
        message="像元分辨率超出模型输入范围，禁止自动推理。",
    )


def _temporal_check(
    asset: RasterAsset,
    *,
    now: datetime | None,
) -> CheckItem:
    expected = {
        "acquired_at": "timezone-aware and not in the future",
        "model_training_window": None,
    }
    acquired_at = asset.acquired_at
    if acquired_at is None:
        return CheckItem(
            name="acquisition_time",
            status="warning",
            expected=expected,
            actual=None,
            message="缺少带时区的采集时间，无法完成时相有效性检查。",
        )
    if acquired_at.tzinfo is None or acquired_at.utcoffset() is None:
        return CheckItem(
            name="acquisition_time",
            status="warning",
            expected=expected,
            actual=acquired_at.isoformat(),
            message="采集时间未带时区，无法可靠核验时相。",
        )
    checked_at = now or datetime.now(timezone.utc)
    if checked_at.tzinfo is None or checked_at.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if acquired_at.astimezone(timezone.utc) > checked_at.astimezone(timezone.utc) + timedelta(minutes=5):
        return CheckItem(
            name="acquisition_time",
            status="fail",
            expected=expected,
            actual=acquired_at.isoformat(),
            message="采集时间晚于当前时间，时相元数据不可信，禁止自动推理。",
        )
    return CheckItem(
        name="acquisition_time",
        status="pass",
        expected=expected,
        actual=acquired_at.isoformat(),
        message=(
            "采集时间完整且有效；模型清单未声明训练时相窗口，"
            "因此该检查不证明领域时相一致。"
        ),
    )


def _phase_order_check(
    pre_event: RasterAsset,
    post_event: RasterAsset,
) -> CheckItem:
    expected = "pre_event.acquired_at <= post_event.acquired_at"
    pre_time = pre_event.acquired_at
    post_time = post_event.acquired_at
    actual = {
        "pre_event": pre_time.isoformat() if pre_time else None,
        "post_event": post_time.isoformat() if post_time else None,
    }
    if (
        pre_time is None
        or post_time is None
        or pre_time.tzinfo is None
        or post_time.tzinfo is None
        or pre_time.utcoffset() is None
        or post_time.utcoffset() is None
    ):
        return CheckItem(
            name="pre_post_phase_order",
            status="warning",
            expected=expected,
            actual=actual,
            message="灾前或灾后采集时间不完整，无法核验时相先后关系。",
        )
    if pre_time.astimezone(timezone.utc) > post_time.astimezone(timezone.utc):
        return CheckItem(
            name="pre_post_phase_order",
            status="fail",
            expected=expected,
            actual=actual,
            message="灾前影像时间晚于灾后影像，禁止自动推理。",
        )
    return CheckItem(
        name="pre_post_phase_order",
        status="pass",
        expected=expected,
        actual=actual,
        message="灾前与灾后影像的采集先后关系有效。",
    )


def _summarize(
    checks: Iterable[CheckItem],
) -> tuple[str, str]:
    values = tuple(checks)
    if any(item.status == "fail" for item in values):
        return "fail", "not_applicable"
    if any(item.status == "warning" for item in values):
        return "warning", "unknown"
    return "pass", "applicable"


def _warnings(asset: RasterAsset, checks: Iterable[CheckItem]) -> tuple[str, ...]:
    warnings = []
    if asset.is_substitute:
        warnings.append(
            "该资产标记为 is_substitute=true；仅可验证系统流程，"
            "不得据此宣称真实灾区精度。"
        )
    if any(item.name == "acquisition_time" and item.status == "pass" for item in checks):
        warnings.append(
            "模型清单没有训练时相窗口，时相检查只验证采集时间完整性，"
            "不代表影像与训练期同分布。"
        )
    return tuple(warnings)


def _manifest_identity(manifest: Any) -> tuple[str, str]:
    name = getattr(manifest, "model_name", None)
    version = getattr(manifest, "model_version", None)
    if not isinstance(name, str) or not name.strip():
        raise ValueError("manifest.model_name must be a non-empty string")
    if not isinstance(version, str) or not version.strip():
        raise ValueError("manifest.model_version must be a non-empty string")
    return name, version


def _normalize(value: str) -> str:
    return value.strip().casefold().replace("-", "_").replace(" ", "_")


def _resolve_manifest(
    request: DamageRequest,
    *,
    project_root: str | Path | None,
) -> Any:
    identity = (request.model_name, request.model_version)
    if identity in _MANIFEST_REGISTRY:
        return _MANIFEST_REGISTRY[identity]
    root = Path(project_root).resolve() if project_root is not None else _project_root()
    manifest_dir = root / "models" / "manifests"
    failures = []
    for path in sorted(manifest_dir.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            failures.append(f"{path.name}: {exc}")
            continue
        if (payload.get("model_name"), payload.get("model_version")) != identity:
            continue
        try:
            from remote_image.core.serialization import from_payload

            return from_payload(ModelManifest, payload)
        except (TypeError, ValueError) as exc:
            failures.append(f"{path.name}: public v2 manifest: {exc}")
        try:
            from remote_image.modules.damage.manifest import (
                ModelManifest as C2DraftManifest,
            )

            return C2DraftManifest.from_dict(payload)
        except (TypeError, ValueError) as exc:
            failures.append(f"{path.name}: C2 draft manifest: {exc}")
    detail = f" Checked {manifest_dir}."
    if failures:
        detail += " " + " | ".join(failures)
    raise UavManifestResolutionError(
        "No usable manifest was registered or found for "
        f"{request.model_name!r} {request.model_version!r}."
        + detail
    )


def _project_root() -> Path:
    return Path(__file__).resolve().parents[4]


def _default_predictor() -> UavPredictor:
    from remote_image.core.model_runtime import default_damage_runtime

    def run(
        request: DamageRequest,
        options: InferenceOptions | None,
    ) -> DamageResult:
        return default_damage_runtime.run_damage(request, options)

    return run


def _write_report_beside_metadata(
    result: DamageResult,
    report: ApplicabilityReport,
) -> Path | None:
    metadata_path = result.artifacts.get("metadata")
    if metadata_path is None:
        return None
    report_path = metadata_path.parent / "uav_applicability.json"
    report_path.write_text(
        json.dumps(to_payload(report), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return report_path
