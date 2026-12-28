"""C2 Stage 4 evaluation metrics and object matching.

This module keeps the Stage 2 CSV helpers working while adding the exact
Stage 4 rules:

* zero-denominator per-class F1 is reported as ``None`` (JSON ``null``);
* an incomplete four-class label set cannot pass the macro-F1 target;
* object predictions use deterministic maximum-cardinality, maximum-IoU
  one-to-one matching;
* a wrong class contributes both a false negative to the true class and a
  false positive to the predicted class;
* ``un-classified`` is retained as a public class.
"""

from __future__ import annotations

from collections import Counter
import csv
from dataclasses import dataclass
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

from .manifest import DAMAGE_CLASSES


DAMAGE4 = DAMAGE_CLASSES[:4]
CLASS_INDEX = {name: index for index, name in enumerate(DAMAGE_CLASSES)}
TARGET_MACRO_F1_DAMAGE4 = 0.60
FROZEN_BASELINE_MINOR_F1 = 0.0005256241787122207
FROZEN_BASELINE_MAJOR_F1 = 0.09807355516637477


class EvaluationInputError(ValueError):
    """Raised when labels or predictions violate the evaluation contract."""


@dataclass(frozen=True)
class DetectedObject:
    """One georeferenced or pixel-coordinate object in an end-to-end test."""

    object_id: str
    damage_class: str
    geometry: Any
    sample_id: str | None = None

    def __post_init__(self) -> None:
        if not self.object_id.strip():
            raise EvaluationInputError("object_id must not be empty")
        if self.damage_class not in DAMAGE_CLASSES:
            raise EvaluationInputError(
                f"invalid damage_class {self.damage_class!r}"
            )
        if self.sample_id is not None and not self.sample_id.strip():
            raise EvaluationInputError("sample_id must not be blank when provided")


@dataclass(frozen=True)
class ObjectMatch:
    truth: DetectedObject
    prediction: DetectedObject
    iou: float
    class_correct: bool

    @property
    def outcome(self) -> str:
        return "true_positive" if self.class_correct else "class_mismatch"


@dataclass(frozen=True)
class ObjectMatchResult:
    matches: tuple[ObjectMatch, ...]
    unmatched_truth: tuple[DetectedObject, ...]
    unmatched_predictions: tuple[DetectedObject, ...]


def read_class_map(
    path: Path,
    *,
    id_column: str = "building_id",
    class_column: str = "damage_class",
) -> dict[str, str]:
    path = Path(path)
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


def _round(value: float | None, digits: int = 6) -> float | None:
    """Keep full precision for threshold decisions.

    The ``digits`` argument is retained for callers that previously expected a
    display-oriented helper. Stage 4 target checks must not lose the small
    difference between a model and the frozen rare-class baseline.
    """

    del digits
    return None if value is None else float(value)


def _safe_divide(numerator: int | float, denominator: int | float) -> float | None:
    return float(numerator / denominator) if denominator else None


def _f1_from_counts(tp: int, fp: int, fn: int) -> float | None:
    denominator = 2 * tp + fp + fn
    return (2.0 * tp / denominator) if denominator else None


def _metrics_from_class_counts(
    true_counts: Mapping[str, int],
    predicted_counts: Mapping[str, int],
    true_positive: Mapping[str, int],
) -> tuple[dict[str, dict[str, int | float | None]], dict[str, Any], list[str]]:
    per_class: dict[str, dict[str, int | float | None]] = {}
    warnings: list[str] = []
    for name in DAMAGE_CLASSES:
        tp = int(true_positive.get(name, 0))
        support = int(true_counts.get(name, 0))
        predicted = int(predicted_counts.get(name, 0))
        fp = predicted - tp
        fn = support - tp
        if fp < 0 or fn < 0:
            raise EvaluationInputError(
                f"inconsistent counts for {name}: support={support}, "
                f"predicted={predicted}, tp={tp}"
            )
        precision = _safe_divide(tp, tp + fp)
        recall = _safe_divide(tp, tp + fn)
        f1 = _f1_from_counts(tp, fp, fn)
        per_class[name] = {
            "support": support,
            "predicted": predicted,
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": _round(precision),
            "recall": _round(recall),
            "f1": _round(f1),
        }
        if f1 is None:
            warnings.append(f"class {name} has zero support and zero predictions; F1 is NA")
        elif support == 0:
            warnings.append(f"class {name} has zero labeled support")
        elif predicted == 0:
            warnings.append(f"class {name} has zero predictions")

    damage4_f1 = [per_class[name]["f1"] for name in DAMAGE4]
    macro_damage4 = (
        None
        if any(value is None for value in damage4_f1)
        else sum(float(value) for value in damage4_f1) / 4.0
    )
    all_f1 = [per_class[name]["f1"] for name in DAMAGE_CLASSES]
    macro_all = (
        None
        if any(value is None for value in all_f1)
        else sum(float(value) for value in all_f1) / len(DAMAGE_CLASSES)
    )
    return per_class, {
        "macro_f1_damage4": _round(macro_damage4),
        "macro_f1_all_classes": _round(macro_all),
        "classes_complete_damage4": all(
            int(true_counts.get(name, 0)) > 0 for name in DAMAGE4
        ),
    }, warnings


def evaluate_classification(
    labels: Mapping[str, str],
    predictions: Mapping[str, str],
    *,
    event_id: str,
    model_name: str | None = None,
    model_version: str | None = None,
) -> dict[str, Any]:
    """Evaluate classification with frozen footprints and exact class IDs.

    This legacy mapping-based API is kept for existing scripts. Stage 4 callers
    should use ``evaluate_footprint_predictions`` in ``stage4.py`` to obtain the
    public v2 ``EvaluationReport`` object.
    """

    if not labels:
        raise EvaluationInputError("labels must not be empty")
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
    for name, damage_class in list(labels.items()) + list(predictions.items()):
        if damage_class not in DAMAGE_CLASSES:
            raise EvaluationInputError(
                f"{name}: invalid damage_class {damage_class!r}"
            )

    matrix = [[0 for _ in DAMAGE_CLASSES] for _ in DAMAGE_CLASSES]
    true_counts = Counter(labels.values())
    predicted_counts = Counter(predictions.values())
    true_positive = Counter()
    correct = 0
    for building_id, true_class in labels.items():
        predicted_class = predictions[building_id]
        matrix[CLASS_INDEX[true_class]][CLASS_INDEX[predicted_class]] += 1
        if true_class == predicted_class:
            correct += 1
            true_positive[true_class] += 1

    per_class, overall, warnings = _metrics_from_class_counts(
        true_counts, predicted_counts, true_positive
    )
    class_counts = {name: int(true_counts.get(name, 0)) for name in DAMAGE_CLASSES}
    accuracy = _safe_divide(correct, len(labels))
    if class_counts["un-classified"]:
        warnings.append(
            "un-classified examples are retained in accuracy and confusion counts"
        )

    return {
        "schema_version": "evaluation-report-0.1-draft",
        "status": "computed",
        "event_id": event_id,
        "model_name": model_name,
        "model_version": model_version,
        "sample_count": len(labels),
        "class_distribution": class_counts,
        "overall": {
            "accuracy": _round(accuracy),
            "macro_f1_all_classes": overall["macro_f1_all_classes"],
            "macro_f1_damage4": overall["macro_f1_damage4"],
            "mean_recall_damage4": (
                None
                if any(per_class[name]["recall"] is None for name in DAMAGE4)
                else round(
                    sum(float(per_class[name]["recall"]) for name in DAMAGE4) / 4.0,
                    6,
                )
            ),
        },
        "per_class": per_class,
        "confusion_matrix": {
            "labels": list(DAMAGE_CLASSES),
            "rows": matrix,
        },
        "warnings": warnings,
    }


def _bbox_numbers(value: Any) -> tuple[float, float, float, float] | None:
    if isinstance(value, Mapping):
        if "bbox" not in value:
            return None
        value = value["bbox"]
    if (
        isinstance(value, Sequence)
        and not isinstance(value, (str, bytes))
        and len(value) == 4
        and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value)
    ):
        xmin, ymin, xmax, ymax = (float(v) for v in value)
        if xmax < xmin:
            xmin, xmax = xmax, xmin
        if ymax < ymin:
            ymin, ymax = ymax, ymin
        return xmin, ymin, xmax, ymax
    return None


def _geojson_positions(value: Any):
    if isinstance(value, (list, tuple)):
        if (
            len(value) >= 2
            and isinstance(value[0], (int, float))
            and isinstance(value[1], (int, float))
        ):
            yield float(value[0]), float(value[1])
        else:
            for item in value:
                yield from _geojson_positions(item)


def geometry_bbox(geometry: Any) -> tuple[float, float, float, float] | None:
    """Return a bbox for a box, GeoJSON geometry, or Shapely-like object."""

    direct = _bbox_numbers(geometry)
    if direct is not None:
        return direct
    if hasattr(geometry, "bounds"):
        values = tuple(float(v) for v in geometry.bounds)
        if len(values) == 4:
            return values  # type: ignore[return-value]
    if isinstance(geometry, Mapping):
        if geometry.get("type") == "Feature":
            return geometry_bbox(geometry.get("geometry"))
        if geometry.get("type") in {"Polygon", "MultiPolygon"}:
            positions = list(_geojson_positions(geometry.get("coordinates")))
            if positions:
                xs = [x for x, _ in positions]
                ys = [y for _, y in positions]
                return min(xs), min(ys), max(xs), max(ys)
    return None


def _box_iou(
    left: tuple[float, float, float, float],
    right: tuple[float, float, float, float],
) -> float:
    ix1 = max(left[0], right[0])
    iy1 = max(left[1], right[1])
    ix2 = min(left[2], right[2])
    iy2 = min(left[3], right[3])
    intersection = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if intersection == 0:
        return 0.0
    left_area = max(0.0, left[2] - left[0]) * max(0.0, left[3] - left[1])
    right_area = max(0.0, right[2] - right[0]) * max(0.0, right[3] - right[1])
    union = left_area + right_area - intersection
    return intersection / union if union > 0 else 0.0


def geometry_iou(left: Any, right: Any) -> float:
    """Compute IoU for bboxes or, when available, exact Shapely geometries."""

    left_box = _bbox_numbers(left)
    right_box = _bbox_numbers(right)
    if left_box is not None and right_box is not None:
        return _box_iou(left_box, right_box)

    try:
        from shapely.geometry import shape
    except ImportError as exc:
        raise EvaluationInputError(
            "polygon IoU requires Shapely; bbox lists [xmin, ymin, xmax, ymax] "
            "are supported without it"
        ) from exc

    def as_geometry(value: Any):
        if isinstance(value, Mapping):
            if value.get("type") == "Feature":
                value = value.get("geometry")
            return shape(value)
        return value

    left_geometry = as_geometry(left)
    right_geometry = as_geometry(right)
    if not (
        hasattr(left_geometry, "intersection")
        and hasattr(left_geometry, "union")
        and hasattr(left_geometry, "area")
    ):
        raise EvaluationInputError(
            "geometry must be [xmin, ymin, xmax, ymax], GeoJSON or Shapely-like"
        )
    union = float(left_geometry.union(right_geometry).area)
    return (
        float(left_geometry.intersection(right_geometry).area) / union
        if union > 0
        else 0.0
    )


def _linear_assignment_min(cost: Sequence[Sequence[float]]) -> tuple[int, ...]:
    """Hungarian algorithm for a rectangular matrix with rows <= columns."""

    if not cost or not cost[0]:
        return ()
    n = len(cost)
    m = len(cost[0])
    if n > m:
        raise EvaluationInputError("assignment matrix needs rows <= columns")
    u = [0.0] * (n + 1)
    v = [0.0] * (m + 1)
    p = [0] * (m + 1)
    way = [0] * (m + 1)
    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = [math.inf] * (m + 1)
        used = [False] * (m + 1)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta = math.inf
            j1 = 0
            for j in range(1, m + 1):
                if used[j]:
                    continue
                current = cost[i0 - 1][j - 1] - u[i0] - v[j]
                if current < minv[j]:
                    minv[j] = current
                    way[j] = j0
                if minv[j] < delta:
                    delta = minv[j]
                    j1 = j
            for j in range(0, m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    assignment = [-1] * n
    for j in range(1, m + 1):
        if p[j] != 0:
            assignment[p[j] - 1] = j - 1
    return tuple(assignment)


def match_objects(
    truth: Sequence[DetectedObject],
    predictions: Sequence[DetectedObject],
    *,
    iou_threshold: float = 0.5,
) -> ObjectMatchResult:
    """One-to-one match objects, maximizing matched count then total IoU."""

    if not 0 < iou_threshold <= 1:
        raise EvaluationInputError("iou_threshold must be in (0, 1]")
    if not truth or not predictions:
        return ObjectMatchResult(
            matches=(),
            unmatched_truth=tuple(truth),
            unmatched_predictions=tuple(predictions),
        )

    ious = [
        [geometry_iou(left.geometry, right.geometry) for right in predictions]
        for left in truth
    ]
    # A real eligible edge dominates every possible dummy assignment; among
    # equally large matchings (and among subsets of the same truth rows), the
    # secondary score maximizes total IoU.
    reward_base = 1_000_000.0
    forbidden = -1_000_000_000_000.0
    negative_rewards: list[list[float]] = []
    for row in ious:
        rewards: list[float] = []
        for column_index in range(len(predictions)):
            value = row[column_index]
            rewards.append(
                reward_base + value
                if value >= iou_threshold
                else forbidden
            )
        rewards.extend([0.0] * len(truth))
        negative_rewards.append([-value for value in rewards])
    assignment = _linear_assignment_min(negative_rewards)

    matches: list[ObjectMatch] = []
    matched_truth: set[int] = set()
    matched_predictions: set[int] = set()
    for truth_index, column in enumerate(assignment):
        if column < 0 or column >= len(predictions):
            continue
        value = ious[truth_index][column]
        if value < iou_threshold:
            continue
        left = truth[truth_index]
        right = predictions[column]
        matches.append(
            ObjectMatch(
                truth=left,
                prediction=right,
                iou=value,
                class_correct=left.damage_class == right.damage_class,
            )
        )
        matched_truth.add(truth_index)
        matched_predictions.add(column)
    return ObjectMatchResult(
        matches=tuple(
            sorted(
                matches,
                key=lambda item: (item.truth.object_id, item.prediction.object_id),
            )
        ),
        unmatched_truth=tuple(
            item for index, item in enumerate(truth) if index not in matched_truth
        ),
        unmatched_predictions=tuple(
            item
            for index, item in enumerate(predictions)
            if index not in matched_predictions
        ),
    )


def evaluate_object_lists(
    truth: Sequence[DetectedObject],
    predictions: Sequence[DetectedObject],
    *,
    iou_threshold: float = 0.5,
) -> dict[str, Any]:
    """Compute end-to-end object counts without grouping across images."""

    match_result = match_objects(truth, predictions, iou_threshold=iou_threshold)
    true_counts = Counter(item.damage_class for item in truth)
    predicted_counts = Counter(item.damage_class for item in predictions)
    true_positive = Counter()
    matrix = [[0 for _ in DAMAGE_CLASSES] for _ in DAMAGE_CLASSES]
    for match in match_result.matches:
        matrix[CLASS_INDEX[match.truth.damage_class]][
            CLASS_INDEX[match.prediction.damage_class]
        ] += 1
        if match.class_correct:
            true_positive[match.truth.damage_class] += 1

    per_class, class_metrics, warnings = _metrics_from_class_counts(
        true_counts, predicted_counts, true_positive
    )
    localization_tp = len(match_result.matches)
    localization_fp = len(predictions) - localization_tp
    localization_fn = len(truth) - localization_tp
    localization_precision = _safe_divide(
        localization_tp, localization_tp + localization_fp
    )
    localization_recall = _safe_divide(
        localization_tp, localization_tp + localization_fn
    )
    localization_f1 = _f1_from_counts(
        localization_tp, localization_fp, localization_fn
    )
    correct_classes = sum(match.class_correct for match in match_result.matches)
    classification_accuracy = _safe_divide(
        correct_classes, len(match_result.matches)
    )
    total_tp = sum(true_positive.values())
    total_fp = len(predictions) - total_tp
    total_fn = len(truth) - total_tp
    object_f1 = _f1_from_counts(total_tp, total_fp, total_fn)
    unclassified_predictions = int(predicted_counts.get("un-classified", 0))
    if unclassified_predictions:
        warnings.append(
            f"{unclassified_predictions} predicted objects remain un-classified and were retained"
        )

    class_counts = {name: int(true_counts.get(name, 0)) for name in DAMAGE_CLASSES}
    return {
        "match_result": match_result,
        "class_counts": class_counts,
        "per_class": per_class,
        "confusion_matrix": matrix,
        "metrics": {
            "sample_count": len(truth),
            "prediction_count": len(predictions),
            "localization_tp": localization_tp,
            "localization_fp": localization_fp,
            "localization_fn": localization_fn,
            "localization_precision": _round(localization_precision),
            "localization_recall": _round(localization_recall),
            "localization_f1": _round(localization_f1),
            "matched_object_count": len(match_result.matches),
            "classification_accuracy_on_matched": _round(classification_accuracy),
            "classification_tp": total_tp,
            "classification_fp": total_fp,
            "classification_fn": total_fn,
            "object_f1": _round(object_f1),
            "macro_f1_damage4": class_metrics["macro_f1_damage4"],
            "macro_f1_all_classes": class_metrics["macro_f1_all_classes"],
            "classes_complete_damage4": class_metrics["classes_complete_damage4"],
            "unclassified_rate": _round(
                _safe_divide(unclassified_predictions, len(predictions))
                if predictions
                else None
            ),
            "iou_threshold": iou_threshold,
        },
        "warnings": warnings,
    }
