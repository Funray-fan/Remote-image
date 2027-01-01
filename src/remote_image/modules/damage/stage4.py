"""C2 Stage 4 baseline evaluation entry points.

The public evaluation functions consume precomputed model outputs from an
explicit prediction directory. Model execution is deliberately kept outside
this module so that the same frozen predictions can be re-evaluated without
loading network weights or a GPU framework.

Prediction layout used by :func:`evaluate_model` and
:func:`evaluate_end_to_end`::

    <DatasetManifest parent>/
      predictions/
        <model_name>/
          <model_version>/
            <split>/
              <sample_id>.csv          # frozen-footprint class predictions
              <sample_id>.json         # end-to-end object predictions

Raw masks and rasters are not interpreted here. The training/evaluation
adapter is responsible for producing the object-level JSON files.
"""

from __future__ import annotations

from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
from html import escape
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from remote_image.core.contracts import (
    CheckItem,
    DatasetManifest,
    DatasetSplit,
    EvaluationReport,
    ModelArtifact,
)
from remote_image.core.serialization import from_payload, to_payload

from .evaluation import (
    DAMAGE4,
    CLASS_INDEX,
    FROZEN_BASELINE_MAJOR_F1,
    FROZEN_BASELINE_MINOR_F1,
    TARGET_MACRO_F1_DAMAGE4,
    DetectedObject,
    EvaluationInputError,
    ObjectMatch,
    _metrics_from_class_counts,
    _round,
    _safe_divide,
    evaluate_classification,
    evaluate_object_lists,
    geometry_bbox,
    read_class_map,
)
from .manifest import DAMAGE_CLASSES


@dataclass(frozen=True)
class _EvaluationIdentity:
    model_name: str
    model_version: str
    dataset_name: str
    dataset_version: str
    split: str
    seed: int
    split_strategy: str
    spatial_overlap_checked: bool


def _target_checks(
    per_class: Mapping[str, Mapping[str, Any]],
    class_counts: Mapping[str, int],
) -> tuple[tuple[CheckItem, ...], tuple[str, ...]]:
    missing = [name for name in DAMAGE4 if int(class_counts.get(name, 0)) == 0]
    checks: list[CheckItem] = [
        CheckItem(
            name="damage4_class_completeness",
            status="warning" if missing else "pass",
            expected="all four damage classes have labeled support",
            actual={"missing": missing},
            message=(
                "四类真实标注不完整，不能签认四类宏平均 F1。"
                if missing
                else "四类真实标注均存在。"
            ),
        )
    ]
    macro = None
    if not missing:
        values = [per_class[name]["f1"] for name in DAMAGE4]
        macro = (
            None
            if any(value is None for value in values)
            else sum(float(value) for value in values) / 4.0
        )
    checks.append(
        CheckItem(
            name="macro_f1_damage4_target",
            status=(
                "warning"
                if macro is None
                else "pass"
                if macro >= TARGET_MACRO_F1_DAMAGE4
                else "fail"
            ),
            expected=f">= {TARGET_MACRO_F1_DAMAGE4:.2f}",
            actual=macro,
            message=(
                "缺少完整四类标注，暂不可判定。"
                if macro is None
                else "达到给定轮廓四类宏平均目标。"
                if macro >= TARGET_MACRO_F1_DAMAGE4
                else "未达到给定轮廓四类宏平均目标。"
            ),
        )
    )
    for class_name, baseline, label in (
        ("minor-damage", FROZEN_BASELINE_MINOR_F1, "minor"),
        ("major-damage", FROZEN_BASELINE_MAJOR_F1, "major"),
    ):
        value = per_class[class_name]["f1"]
        supported = int(class_counts.get(class_name, 0)) > 0
        checks.append(
            CheckItem(
                name=f"{label}_above_frozen_baseline",
                status=(
                    "warning"
                    if not supported or value is None
                    else "pass"
                    if float(value) > baseline
                    else "fail"
                ),
                expected=f"> {baseline:.12f}",
                actual=value,
                message=(
                    f"{class_name} 缺少真实样本或预测，暂不可判定。"
                    if not supported or value is None
                    else f"{class_name} 高于冻结基线。"
                    if float(value) > baseline
                    else f"{class_name} 未高于冻结基线。"
                ),
            )
        )
    warnings: list[str] = []
    if missing:
        warnings.append(
            "four-class target is not signable because labeled support is missing: "
            + ", ".join(missing)
        )
    return tuple(checks), tuple(warnings)


def _report_status(checks: Sequence[CheckItem], warnings: Sequence[str]) -> str:
    # The top-level status describes the report quality. A model missing its
    # accuracy target is valid evidence, so it is warning rather than fail.
    return "pass" if all(item.status == "pass" for item in checks) and not warnings else "warning"


def _write_report(report: EvaluationReport, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(to_payload(report), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def evaluate_footprint_predictions(
    labels: Mapping[str, str],
    predictions: Mapping[str, str],
    *,
    identity: _EvaluationIdentity,
    output_dir: Path | None = None,
    limitations: Sequence[str] = (),
) -> EvaluationReport:
    """Build a v2 report for classification with frozen ground-truth footprints."""

    raw = evaluate_classification(
        labels,
        predictions,
        event_id=identity.dataset_name,
        model_name=identity.model_name,
        model_version=identity.model_version,
    )
    per_class = raw["per_class"]
    class_counts = raw["class_distribution"]
    checks, check_warnings = _target_checks(per_class, class_counts)
    checks = (
        *checks,
        CheckItem(
            name="spatial_overlap_check",
            status=(
                "pass" if identity.spatial_overlap_checked else "warning"
            ),
            expected="spatial_overlap_checked=true",
            actual=identity.spatial_overlap_checked,
            message=(
                "数据清单声明已完成空间重叠检查。"
                if identity.spatial_overlap_checked
                else "未完成空间重叠检查，不能签认无空间泄漏。"
            ),
        ),
    )
    warnings = list(dict.fromkeys([*raw["warnings"], *check_warnings]))
    metrics = {
        "evaluation_mode": "given_footprints",
        "building_accuracy": raw["overall"]["accuracy"],
        "macro_f1_damage4": raw["overall"]["macro_f1_damage4"],
        "macro_f1_all_classes": raw["overall"]["macro_f1_all_classes"],
        "unclassified_rate": _round(
            _safe_divide(
                sum(value == "un-classified" for value in predictions.values()),
                len(predictions),
            )
        ),
        "class_counts_complete_damage4": all(
            class_counts[name] > 0 for name in DAMAGE4
        ),
    }
    artifacts: dict[str, Path] = {}
    if output_dir is not None:
        artifacts["evaluation"] = Path(output_dir) / "evaluation.json"
    report = EvaluationReport(
        status=_report_status(checks, warnings),  # type: ignore[arg-type]
        checks=checks,
        metrics=metrics,
        warnings=tuple(warnings),
        artifacts=artifacts,
        model_name=identity.model_name,
        model_version=identity.model_version,
        dataset_name=identity.dataset_name,
        dataset_version=identity.dataset_version,
        split=identity.split,  # type: ignore[arg-type]
        sample_count=len(labels),
        class_counts=class_counts,
        seed=identity.seed,
        split_strategy=identity.split_strategy,  # type: ignore[arg-type]
        spatial_overlap_checked=identity.spatial_overlap_checked,
        per_class=per_class,  # type: ignore[arg-type]
        confusion_matrix=tuple(tuple(row) for row in raw["confusion_matrix"]["rows"]),
        limitations=tuple(
            dict.fromkeys(
                [
                    "Classification metrics use ground-truth building footprints.",
                    "These results must not be copied into the end-to-end column.",
                    *limitations,
                ]
            )
        ),
    )
    if output_dir is not None:
        _write_report(report, artifacts["evaluation"])
    return report


def _aggregate_object_results(
    truth_groups: Mapping[str, Sequence[DetectedObject]],
    prediction_groups: Mapping[str, Sequence[DetectedObject]],
    *,
    iou_threshold: float,
) -> dict[str, Any]:
    all_matches: list[ObjectMatch] = []
    all_unmatched_truth: list[DetectedObject] = []
    all_unmatched_predictions: list[DetectedObject] = []
    true_counts: Counter[str] = Counter()
    predicted_counts: Counter[str] = Counter()
    true_positive: Counter[str] = Counter()
    matrix = [[0 for _ in DAMAGE_CLASSES] for _ in DAMAGE_CLASSES]
    total_truth = 0
    total_predictions = 0
    warnings: list[str] = []

    for sample_id in sorted(set(truth_groups) | set(prediction_groups)):
        truth = tuple(truth_groups.get(sample_id, ()))
        predictions = tuple(prediction_groups.get(sample_id, ()))
        total_truth += len(truth)
        total_predictions += len(predictions)
        result = evaluate_object_lists(
            truth, predictions, iou_threshold=iou_threshold
        )
        match_result = result["match_result"]
        all_matches.extend(match_result.matches)
        all_unmatched_truth.extend(match_result.unmatched_truth)
        all_unmatched_predictions.extend(match_result.unmatched_predictions)
        warnings.extend(f"{sample_id}: {item}" for item in result["warnings"])
        for name in DAMAGE_CLASSES:
            true_counts[name] += int(result["class_counts"].get(name, 0))
            predicted_counts[name] += int(result["per_class"][name]["predicted"])
            true_positive[name] += int(result["per_class"][name]["tp"])
        for row_index in range(len(DAMAGE_CLASSES)):
            for column_index in range(len(DAMAGE_CLASSES)):
                matrix[row_index][column_index] += int(
                    result["confusion_matrix"][row_index][column_index]
                )

    per_class, class_metrics, metric_warnings = _metrics_from_class_counts(
        true_counts, predicted_counts, true_positive
    )
    warnings.extend(metric_warnings)
    localization_tp = len(all_matches)
    localization_fp = total_predictions - localization_tp
    localization_fn = total_truth - localization_tp
    matched_correct = sum(match.class_correct for match in all_matches)
    total_tp = sum(true_positive.values())
    total_fp = total_predictions - total_tp
    total_fn = total_truth - total_tp
    return {
        "matches": all_matches,
        "unmatched_truth": all_unmatched_truth,
        "unmatched_predictions": all_unmatched_predictions,
        "class_counts": {
            name: int(true_counts.get(name, 0)) for name in DAMAGE_CLASSES
        },
        "per_class": per_class,
        "confusion_matrix": matrix,
        "warnings": list(dict.fromkeys(warnings)),
        "metrics": {
            "evaluation_mode": "end_to_end",
            "sample_count": total_truth,
            "prediction_count": total_predictions,
            "image_count": len(set(truth_groups) | set(prediction_groups)),
            "localization_tp": localization_tp,
            "localization_fp": localization_fp,
            "localization_fn": localization_fn,
            "localization_precision": _round(
                _safe_divide(localization_tp, localization_tp + localization_fp)
            ),
            "localization_recall": _round(
                _safe_divide(localization_tp, localization_tp + localization_fn)
            ),
            "localization_f1": _round(
                _safe_divide(2 * localization_tp, 2 * localization_tp + localization_fp + localization_fn)
            ),
            "matched_object_count": len(all_matches),
            "classification_accuracy_on_matched": _round(
                _safe_divide(matched_correct, len(all_matches))
            ),
            "classification_tp": total_tp,
            "classification_fp": total_fp,
            "classification_fn": total_fn,
            "object_f1": _round(
                _safe_divide(2 * total_tp, 2 * total_tp + total_fp + total_fn)
            ),
            "macro_f1_damage4": class_metrics["macro_f1_damage4"],
            "macro_f1_all_classes": class_metrics["macro_f1_all_classes"],
            "classes_complete_damage4": class_metrics["classes_complete_damage4"],
            "unclassified_rate": _round(
                _safe_divide(predicted_counts["un-classified"], total_predictions)
            ),
            "iou_threshold": iou_threshold,
        },
    }


def _write_matches_csv(
    matches: Sequence[ObjectMatch],
    unmatched_truth: Sequence[DetectedObject],
    unmatched_predictions: Sequence[DetectedObject],
    path: Path,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "sample_id",
                "outcome",
                "truth_id",
                "prediction_id",
                "iou",
                "truth_class",
                "prediction_class",
            ],
        )
        writer.writeheader()
        for match in matches:
            writer.writerow(
                {
                    "sample_id": match.truth.sample_id or match.prediction.sample_id or "",
                    "outcome": match.outcome,
                    "truth_id": match.truth.object_id,
                    "prediction_id": match.prediction.object_id,
                    "iou": f"{match.iou:.6f}",
                    "truth_class": match.truth.damage_class,
                    "prediction_class": match.prediction.damage_class,
                }
            )
        for item in unmatched_truth:
            writer.writerow(
                {
                    "sample_id": item.sample_id or "",
                    "outcome": "missed_truth",
                    "truth_id": item.object_id,
                    "prediction_id": "",
                    "iou": "",
                    "truth_class": item.damage_class,
                    "prediction_class": "",
                }
            )
        for item in unmatched_predictions:
            writer.writerow(
                {
                    "sample_id": item.sample_id or "",
                    "outcome": "false_positive",
                    "truth_id": "",
                    "prediction_id": item.object_id,
                    "iou": "",
                    "truth_class": "",
                    "prediction_class": item.damage_class,
                }
            )


def _write_misses_svg(
    truth_groups: Mapping[str, Sequence[DetectedObject]],
    prediction_groups: Mapping[str, Sequence[DetectedObject]],
    path: Path,
    *,
    iou_threshold: float,
) -> None:
    """Write an inspectable bbox schematic for matched, missed and extra objects."""

    sample_ids = sorted(set(truth_groups) | set(prediction_groups))
    columns = 3
    panel_w, panel_h = 380, 260
    rows = max(1, (len(sample_ids) + columns - 1) // columns)
    width = columns * panel_w
    height = rows * panel_h + 40
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#f8fafc"/>',
        '<text x="16" y="26" font-family="sans-serif" font-size="16" fill="#0f172a">'
        'End-to-end object schematic: green=TP, orange=false positive/mismatch, red=missed truth'
        '</text>',
    ]
    if not sample_ids:
        parts.append(
            '<text x="16" y="80" font-family="sans-serif" font-size="14" '
            'fill="#64748b">No objects were supplied.</text>'
        )
    for index, sample_id in enumerate(sample_ids):
        col = index % columns
        row = index // columns
        x0 = col * panel_w
        y0 = 40 + row * panel_h
        truth = list(truth_groups.get(sample_id, ()))
        predictions = list(prediction_groups.get(sample_id, ()))
        result = evaluate_object_lists(
            truth, predictions, iou_threshold=iou_threshold
        )
        match_result = result["match_result"]
        entries: list[tuple[tuple[float, float, float, float], str, str]] = []
        for match in match_result.matches:
            bbox = geometry_bbox(match.truth.geometry)
            if bbox is not None:
                color = "#16a34a" if match.class_correct else "#f97316"
                entries.append(
                    (
                        bbox,
                        color,
                        f"{match.truth.object_id}:{match.truth.damage_class}"
                        + ("" if match.class_correct else f"->{match.prediction.damage_class}"),
                    )
                )
        for item in match_result.unmatched_truth:
            bbox = geometry_bbox(item.geometry)
            if bbox is not None:
                entries.append((bbox, "#dc2626", f"miss {item.object_id}:{item.damage_class}"))
        for item in match_result.unmatched_predictions:
            bbox = geometry_bbox(item.geometry)
            if bbox is not None:
                entries.append((bbox, "#f97316", f"FP {item.object_id}:{item.damage_class}"))
        parts.append(
            f'<rect x="{x0 + 4}" y="{y0 + 4}" width="{panel_w - 8}" '
            f'height="{panel_h - 8}" fill="white" stroke="#cbd5e1"/>'
        )
        parts.append(
            f'<text x="{x0 + 12}" y="{y0 + 24}" font-family="sans-serif" '
            f'font-size="12" fill="#0f172a">{escape(sample_id)}</text>'
        )
        boxes = [entry[0] for entry in entries]
        if not boxes:
            parts.append(
                f'<text x="{x0 + 12}" y="{y0 + 48}" font-family="sans-serif" '
                f'font-size="11" fill="#64748b">No renderable bbox objects.</text>'
            )
            continue
        min_x = min(box[0] for box in boxes)
        min_y = min(box[1] for box in boxes)
        max_x = max(box[2] for box in boxes)
        max_y = max(box[3] for box in boxes)
        span_x = max(max_x - min_x, 1e-9)
        span_y = max(max_y - min_y, 1e-9)
        plot_x, plot_y = x0 + 18, y0 + 38
        plot_w, plot_h = panel_w - 36, panel_h - 72
        for (xmin, ymin, xmax, ymax), color, label in entries:
            sx = plot_x + (xmin - min_x) / span_x * plot_w
            ex = plot_x + (xmax - min_x) / span_x * plot_w
            sy = plot_y + plot_h - (ymax - min_y) / span_y * plot_h
            ey = plot_y + plot_h - (ymin - min_y) / span_y * plot_h
            parts.append(
                f'<rect x="{sx:.2f}" y="{sy:.2f}" width="{max(ex - sx, 2):.2f}" '
                f'height="{max(ey - sy, 2):.2f}" fill="none" stroke="{color}" stroke-width="2"/>'
            )
            parts.append(
                f'<text x="{sx:.2f}" y="{max(sy - 3, plot_y + 11):.2f}" '
                f'font-family="sans-serif" font-size="9" fill="{color}">{escape(label)}</text>'
            )
    parts.append("</svg>")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(parts) + "\n", encoding="utf-8")


def evaluate_end_to_end_groups(
    truth_groups: Mapping[str, Sequence[DetectedObject]],
    prediction_groups: Mapping[str, Sequence[DetectedObject]],
    *,
    identity: _EvaluationIdentity,
    output_dir: Path,
    iou_threshold: float = 0.5,
    limitations: Sequence[str] = (),
) -> EvaluationReport:
    """Build an end-to-end v2 report from sample-grouped object outputs."""

    if not 0 < iou_threshold <= 1:
        raise EvaluationInputError("iou_threshold must be in (0, 1]")
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    aggregate = _aggregate_object_results(
        truth_groups, prediction_groups, iou_threshold=iou_threshold
    )
    checks, check_warnings = _target_checks(
        aggregate["per_class"], aggregate["class_counts"]
    )
    checks = (
        *checks,
        CheckItem(
            name="object_matching_threshold",
            status="pass",
            expected="IoU >= threshold, one-to-one maximum matching",
            actual=iou_threshold,
            message="对象使用几何一对一最大匹配；类别必须一致才计 TP。",
        ),
        CheckItem(
            name="spatial_overlap_check",
            status=(
                "pass" if identity.spatial_overlap_checked else "warning"
            ),
            expected="spatial_overlap_checked=true",
            actual=identity.spatial_overlap_checked,
            message=(
                "数据清单声明已完成空间重叠检查。"
                if identity.spatial_overlap_checked
                else "未完成空间重叠检查，不能签认无空间泄漏。"
            ),
        ),
    )
    warnings = list(
        dict.fromkeys(
            [*aggregate["warnings"], *check_warnings]
        )
    )
    matches_path = output_dir / "matches.csv"
    misses_path = output_dir / "misses.svg"
    evaluation_path = output_dir / "evaluation.json"
    _write_matches_csv(
        aggregate["matches"],
        aggregate["unmatched_truth"],
        aggregate["unmatched_predictions"],
        matches_path,
    )
    _write_misses_svg(
        truth_groups,
        prediction_groups,
        misses_path,
        iou_threshold=iou_threshold,
    )

    report = EvaluationReport(
        status=_report_status(checks, warnings),  # type: ignore[arg-type]
        checks=checks,
        metrics=aggregate["metrics"],
        warnings=tuple(warnings),
        artifacts={
            "evaluation": evaluation_path,
            "matches": matches_path,
            "misses": misses_path,
        },
        model_name=identity.model_name,
        model_version=identity.model_version,
        dataset_name=identity.dataset_name,
        dataset_version=identity.dataset_version,
        split=identity.split,  # type: ignore[arg-type]
        sample_count=int(aggregate["metrics"]["sample_count"]),
        class_counts=aggregate["class_counts"],
        seed=identity.seed,
        split_strategy=identity.split_strategy,  # type: ignore[arg-type]
        spatial_overlap_checked=identity.spatial_overlap_checked,
        per_class=aggregate["per_class"],  # type: ignore[arg-type]
        confusion_matrix=tuple(tuple(row) for row in aggregate["confusion_matrix"]),
        limitations=tuple(
            dict.fromkeys(
                [
                    "Confusion matrix contains geometrically matched pairs; "
                    "unmatched false positives and missed truth are counted in metrics.",
                    *limitations,
                ]
            )
        ),
    )
    _write_report(report, evaluation_path)
    return report


def _load_dataset_manifest(path: Path) -> DatasetManifest:
    path = Path(path)
    if not path.is_file():
        raise EvaluationInputError(f"dataset manifest does not exist: {path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    return from_payload(DatasetManifest, payload)


def _prediction_root(artifact: ModelArtifact, split_name: str) -> Path:
    return (
        Path(artifact.dataset_manifest_path).parent
        / "predictions"
        / artifact.model_name
        / artifact.model_version
        / split_name
    )


def _read_prediction_map(path: Path) -> dict[str, str]:
    if path.suffix.lower() == ".csv":
        return read_class_map(path)
    if path.suffix.lower() == ".json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, dict) and "predictions" in payload:
            payload = payload["predictions"]
        if isinstance(payload, dict):
            result = {str(key): str(value) for key, value in payload.items()}
        elif isinstance(payload, list):
            result = {}
            for item in payload:
                if not isinstance(item, dict):
                    raise EvaluationInputError(f"{path}: prediction rows must be objects")
                object_id = str(
                    item.get("object_id") or item.get("building_id") or ""
                ).strip()
                if not object_id or object_id in result:
                    raise EvaluationInputError(
                        f"{path}: object_id is missing or duplicated: {object_id!r}"
                    )
                result[object_id] = str(item.get("damage_class") or "").strip()
        else:
            raise EvaluationInputError(f"{path}: unsupported prediction JSON")
        invalid = sorted(
            key for key, value in result.items() if value not in DAMAGE_CLASSES
        )
        if invalid:
            raise EvaluationInputError(
                f"{path}: invalid damage_class for {invalid[:10]}"
            )
        return result
    raise EvaluationInputError(f"unsupported prediction file: {path}")


def _find_prediction_file(root: Path, sample_id: str) -> Path:
    candidates = (
        root / f"{sample_id}.objects.json",
        root / f"{sample_id}.json",
        root / f"{sample_id}.geojson",
        root / f"{sample_id}.csv",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise EvaluationInputError(
        f"missing prediction for sample {sample_id!r}; looked in {root}"
    )


def _identity_for(
    artifact: ModelArtifact,
    split: DatasetSplit,
    manifest: DatasetManifest,
) -> _EvaluationIdentity:
    return _EvaluationIdentity(
        model_name=artifact.model_name,
        model_version=artifact.model_version,
        dataset_name=manifest.dataset_name,
        dataset_version=manifest.dataset_version,
        split=split.name,
        seed=artifact.training_config.seed,
        split_strategy=manifest.split_strategy,
        spatial_overlap_checked=manifest.spatial_overlap_checked,
    )


def _validate_split_membership(split: DatasetSplit, manifest: DatasetManifest) -> None:
    known = {item.sample_id: item for item in manifest.items}
    for item in split.items:
        if item.sample_id not in known:
            raise EvaluationInputError(
                f"split sample {item.sample_id!r} is not present in dataset manifest"
            )
        if item.split != split.name:
            raise EvaluationInputError(
                f"item {item.sample_id!r} declares split {item.split!r}, "
                f"but was supplied in {split.name!r}"
            )


def evaluate_model(artifact: ModelArtifact, split: DatasetSplit) -> EvaluationReport:
    """Evaluate frozen-footprint predictions stored beside the dataset manifest."""

    manifest = _load_dataset_manifest(artifact.dataset_manifest_path)
    _validate_split_membership(split, manifest)
    prediction_root = _prediction_root(artifact, split.name)
    labels: dict[str, str] = {}
    predictions: dict[str, str] = {}
    for item in split.items:
        item_labels = read_class_map(item.label_path)
        prediction_file = _find_prediction_file(prediction_root, item.sample_id)
        item_predictions = _read_prediction_map(prediction_file)
        for object_id, damage_class in item_labels.items():
            labels[f"{item.sample_id}/{object_id}"] = damage_class
        for object_id, damage_class in item_predictions.items():
            predictions[f"{item.sample_id}/{object_id}"] = damage_class
    identity = _identity_for(artifact, split, manifest)
    warnings = []
    if not manifest.spatial_overlap_checked:
        warnings.append(
            "Dataset spatial_overlap_checked=false; spatial leakage is not verified."
        )
    return evaluate_footprint_predictions(
        labels,
        predictions,
        identity=identity,
        limitations=(
            "Predictions were loaded from the frozen sidecar directory; "
            "model execution is verified separately.",
            *warnings,
        ),
    )


def _object_from_record(
    record: Mapping[str, Any],
    *,
    sample_id: str,
    source: Path,
) -> DetectedObject:
    object_id = str(
        record.get("object_id")
        or record.get("building_id")
        or record.get("id")
        or ""
    ).strip()
    damage_class = str(record.get("damage_class") or "").strip()
    if "geometry" in record:
        geometry = record["geometry"]
    elif "bbox" in record:
        geometry = record["bbox"]
    elif all(key in record for key in ("x_min", "y_min", "x_max", "y_max")):
        geometry = [
            record["x_min"],
            record["y_min"],
            record["x_max"],
            record["y_max"],
        ]
    else:
        raise EvaluationInputError(
            f"{source}: object {object_id!r} has no geometry, bbox or bounds"
        )
    return DetectedObject(
        object_id=object_id,
        damage_class=damage_class,
        geometry=geometry,
        sample_id=sample_id,
    )


def _read_object_file(path: Path, sample_id: str) -> tuple[DetectedObject, ...]:
    path = Path(path)
    if not path.is_file():
        raise EvaluationInputError(f"object file does not exist: {path}")
    if path.suffix.lower() in {".json", ".geojson"}:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("type") == "FeatureCollection":
            records = []
            for feature in payload.get("features", []):
                properties = dict(feature.get("properties") or {})
                properties["geometry"] = feature.get("geometry")
                records.append(properties)
        elif isinstance(payload.get("objects"), list):
            records = payload["objects"]
        else:
            raise EvaluationInputError(
                f"{path}: expected FeatureCollection or an 'objects' list"
            )
        return tuple(
            _object_from_record(record, sample_id=sample_id, source=path)
            for record in records
        )
    if path.suffix.lower() == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            fields = set(reader.fieldnames or [])
            if "object_id" not in fields or "damage_class" not in fields:
                raise EvaluationInputError(
                    f"{path}: object CSV requires object_id and damage_class"
                )
            return tuple(
                _object_from_record(row, sample_id=sample_id, source=path)
                for row in reader
            )
    raise EvaluationInputError(f"unsupported object file: {path}")


def evaluate_end_to_end(
    artifact: ModelArtifact,
    split: DatasetSplit,
    output_dir: Path,
    iou_threshold: float = 0.5,
) -> EvaluationReport:
    """Evaluate automatic localization followed by damage classification."""

    if not 0 < iou_threshold <= 1:
        raise EvaluationInputError("iou_threshold must be in (0, 1]")
    manifest = _load_dataset_manifest(artifact.dataset_manifest_path)
    _validate_split_membership(split, manifest)
    prediction_root = _prediction_root(artifact, split.name)
    truth_groups: dict[str, tuple[DetectedObject, ...]] = {}
    prediction_groups: dict[str, tuple[DetectedObject, ...]] = {}
    for item in split.items:
        truth_groups[item.sample_id] = _read_object_file(
            item.label_path, item.sample_id
        )
        prediction_file = _find_prediction_file(prediction_root, item.sample_id)
        prediction_groups[item.sample_id] = _read_object_file(
            prediction_file, item.sample_id
        )
    identity = _identity_for(artifact, split, manifest)
    return evaluate_end_to_end_groups(
        truth_groups,
        prediction_groups,
        identity=identity,
        output_dir=output_dir,
        iou_threshold=iou_threshold,
        limitations=(
            "Object labels and predictions were supplied as standardized sidecar files; "
            "raw raster/mask conversion is a model-runner responsibility.",
        ),
    )
