"""Building-level classification metrics for independent test splits."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from .manifest import DAMAGE_CLASSES


DAMAGE4 = DAMAGE_CLASSES[:4]


class EvaluationInputError(ValueError):
    """Raised when labels and predictions violate the evaluation contract."""


def read_class_map(
    path: Path,
    *,
    id_column: str = "building_id",
    class_column: str = "damage_class",
) -> dict[str, str]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = set(reader.fieldnames or [])
        missing = sorted({id_column, class_column} - fieldnames)
        if missing:
            raise EvaluationInputError(f"{path}: missing columns {missing}")
        result: dict[str, str] = {}
        for row_number, row in enumerate(reader, start=2):
            building_id = (row.get(id_column) or "").strip()
            damage_class = (row.get(class_column) or "").strip()
            if not building_id:
                raise EvaluationInputError(f"{path}:{row_number}: empty building_id")
            if building_id in result:
                raise EvaluationInputError(
                    f"{path}:{row_number}: duplicate building_id {building_id}"
                )
            if damage_class not in DAMAGE_CLASSES:
                raise EvaluationInputError(
                    f"{path}:{row_number}: invalid damage_class {damage_class!r}"
                )
            result[building_id] = damage_class
    if not result:
        raise EvaluationInputError(f"{path}: no data rows")
    return result


def _safe_divide(numerator: int | float, denominator: int | float) -> float:
    return float(numerator / denominator) if denominator else 0.0


def evaluate_classification(
    labels: dict[str, str],
    predictions: dict[str, str],
    *,
    event_id: str,
    model_name: str | None = None,
    model_version: str | None = None,
) -> dict[str, Any]:
    missing_predictions = sorted(labels.keys() - predictions.keys())
    extra_predictions = sorted(predictions.keys() - labels.keys())
    if missing_predictions:
        raise EvaluationInputError(
            f"predictions missing {len(missing_predictions)} labeled buildings: "
            f"{missing_predictions[:10]}"
        )
    if extra_predictions:
        raise EvaluationInputError(
            f"predictions contain {len(extra_predictions)} unknown buildings: "
            f"{extra_predictions[:10]}"
        )

    class_index = {name: index for index, name in enumerate(DAMAGE_CLASSES)}
    matrix = [[0 for _ in DAMAGE_CLASSES] for _ in DAMAGE_CLASSES]
    true_counts = {name: 0 for name in DAMAGE_CLASSES}
    predicted_counts = {name: 0 for name in DAMAGE_CLASSES}
    correct = 0
    for building_id, true_class in labels.items():
        predicted_class = predictions[building_id]
        true_counts[true_class] += 1
        predicted_counts[predicted_class] += 1
        matrix[class_index[true_class]][class_index[predicted_class]] += 1
        correct += int(true_class == predicted_class)

    per_class: dict[str, dict[str, int | float]] = {}
    for name in DAMAGE_CLASSES:
        index = class_index[name]
        true_positive = matrix[index][index]
        precision = _safe_divide(true_positive, predicted_counts[name])
        recall = _safe_divide(true_positive, true_counts[name])
        f1 = _safe_divide(2 * precision * recall, precision + recall)
        per_class[name] = {
            "support": true_counts[name],
            "predicted": predicted_counts[name],
            "precision": round(precision, 6),
            "recall": round(recall, 6),
            "f1": round(f1, 6),
        }

    warnings: list[str] = []
    for name in DAMAGE4:
        if true_counts[name] == 0:
            warnings.append(f"class {name} has no labeled examples")
        if predicted_counts[name] == 0:
            warnings.append(f"class {name} has no predictions")
    if true_counts["un-classified"]:
        warnings.append(
            "un-classified examples are included in overall accuracy and all-class macro-F1"
        )

    macro_all = sum(float(per_class[name]["f1"]) for name in DAMAGE_CLASSES) / len(
        DAMAGE_CLASSES
    )
    macro_damage4 = sum(float(per_class[name]["f1"]) for name in DAMAGE4) / len(DAMAGE4)
    recall_damage4 = sum(float(per_class[name]["recall"]) for name in DAMAGE4) / len(
        DAMAGE4
    )

    return {
        "schema_version": "evaluation-report-0.1-draft",
        "status": "computed",
        "event_id": event_id,
        "model_name": model_name,
        "model_version": model_version,
        "sample_count": len(labels),
        "class_distribution": true_counts,
        "overall": {
            "accuracy": round(_safe_divide(correct, len(labels)), 6),
            "macro_f1_all_classes": round(macro_all, 6),
            "macro_f1_damage4": round(macro_damage4, 6),
            "mean_recall_damage4": round(recall_damage4, 6),
        },
        "per_class": per_class,
        "confusion_matrix": {
            "labels": list(DAMAGE_CLASSES),
            "rows": matrix,
        },
        "warnings": warnings,
    }
