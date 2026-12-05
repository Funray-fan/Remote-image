"""Aggregate pixel probabilities into one result per building."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np

from .manifest import DAMAGE_CLASSES, ManifestError


class AggregationError(ValueError):
    """Raised when building aggregation cannot produce a reliable result."""


@dataclass(frozen=True)
class BuildingPrediction:
    damage_class: str
    confidence: float | None
    reason: str | None
    valid_pixel_count: int
    valid_pixel_fraction: float
    class_scores: dict[str, float]


def aggregate_probability_scores(
    probabilities: np.ndarray,
    valid_mask: np.ndarray,
    *,
    confidence_threshold: float,
    class_names: Sequence[str] = DAMAGE_CLASSES,
    footprint_mask: np.ndarray | None = None,
) -> BuildingPrediction:
    if not 0 <= confidence_threshold <= 1:
        raise AggregationError("confidence_threshold must be in [0,1]")
    probs = np.asarray(probabilities, dtype=np.float64)
    valid = np.asarray(valid_mask, dtype=bool)
    if valid.ndim != 2:
        raise AggregationError("valid_mask must be two-dimensional")
    if footprint_mask is None:
        denominator = valid.size
    else:
        footprint = np.asarray(footprint_mask, dtype=bool)
        if footprint.shape != valid.shape:
            raise AggregationError("footprint_mask and valid_mask shapes differ")
        denominator = int(footprint.sum())
    if probs.ndim == 3:
        if probs.shape[:2] != valid.shape:
            raise AggregationError("probabilities and valid_mask shapes differ")
        if probs.shape[2] != len(class_names):
            raise AggregationError("probability class count does not match class_names")
        valid_count = int(valid.sum())
        if valid_count == 0:
            return BuildingPrediction(
                damage_class="un-classified",
                confidence=None,
                reason="NO_VALID_PIXELS",
                valid_pixel_count=0,
                valid_pixel_fraction=0.0,
                class_scores={name: 0.0 for name in class_names},
            )
        scores_array = probs[valid].mean(axis=0)
    elif probs.ndim == 1:
        if len(probs) != len(class_names):
            raise AggregationError("score vector length does not match class_names")
        valid_count = int(valid.sum())
        if valid_count == 0:
            return BuildingPrediction(
                damage_class="un-classified",
                confidence=None,
                reason="NO_VALID_PIXELS",
                valid_pixel_count=0,
                valid_pixel_fraction=0.0,
                class_scores={name: 0.0 for name in class_names},
            )
        scores_array = probs
    else:
        raise AggregationError("probabilities must be HxWxC or a one-dimensional score vector")

    if np.any(~np.isfinite(scores_array)) or np.any(scores_array < 0):
        raise AggregationError("class scores must be finite and non-negative")

    scores = {name: float(score) for name, score in zip(class_names, scores_array)}
    best_class = max(scores, key=scores.get)
    best_score = scores[best_class]
    fraction = float(valid_count / denominator) if denominator else 0.0
    if best_score < confidence_threshold:
        return BuildingPrediction(
            damage_class="un-classified",
            confidence=best_score,
            reason="BELOW_CONFIDENCE_THRESHOLD",
            valid_pixel_count=valid_count,
            valid_pixel_fraction=fraction,
            class_scores=scores,
        )
    return BuildingPrediction(
        damage_class=best_class,
        confidence=best_score,
        reason=None,
        valid_pixel_count=valid_count,
        valid_pixel_fraction=fraction,
        class_scores=scores,
    )


def aggregate_hard_classes(
    hard_classes: np.ndarray,
    valid_mask: np.ndarray,
    *,
    class_names: Sequence[str] = DAMAGE_CLASSES,
    confidence_threshold: float,
) -> BuildingPrediction:
    hard = np.asarray(hard_classes)
    valid = np.asarray(valid_mask, dtype=bool)
    if hard.shape != valid.shape:
        raise AggregationError("hard_classes and valid_mask shapes differ")
    valid_count = int(valid.sum())
    if valid_count == 0:
        return BuildingPrediction(
            damage_class="un-classified",
            confidence=None,
            reason="NO_VALID_PIXELS",
            valid_pixel_count=0,
            valid_pixel_fraction=0.0,
            class_scores={name: 0.0 for name in class_names},
        )
    values = hard[valid]
    counts = {name: int(np.sum(values == index)) for index, name in enumerate(class_names)}
    scores = {name: count / valid_count for name, count in counts.items()}
    best_class = max(scores, key=scores.get)
    best_score = scores[best_class]
    if best_score < confidence_threshold:
        return BuildingPrediction(
            damage_class="un-classified",
            confidence=best_score,
            reason="BELOW_CONFIDENCE_THRESHOLD",
            valid_pixel_count=valid_count,
            valid_pixel_fraction=float(valid_count / valid.size),
            class_scores=scores,
        )
    return BuildingPrediction(
        damage_class=best_class,
        confidence=best_score,
        reason=None,
        valid_pixel_count=valid_count,
        valid_pixel_fraction=float(valid_count / valid.size),
        class_scores=scores,
    )


def aggregate_probabilities_for_footprints(
    probabilities: np.ndarray,
    valid_mask: np.ndarray,
    transform: object,
    buildings: object,
    *,
    raster_crs: str,
    class_names: Sequence[str] = DAMAGE_CLASSES,
    confidence_threshold: float,
    event_id: str,
    source: str,
    model_name: str,
    model_version: str,
    building_id_field: str = "building_id",
    all_touched: bool = False,
):
    """Return a GeoDataFrame with one row per building.

    Geospatial imports are intentionally delayed so the core algorithms remain
    testable in lightweight environments.
    """

    try:
        import geopandas as gpd
        import rasterio.features
        from shapely.geometry import shape
    except ImportError as exc:
        raise AggregationError(
            "aggregate_probabilities_for_footprints requires "
            "rasterio, geopandas and shapely"
        ) from exc

    probs = np.asarray(probabilities, dtype=np.float64)
    valid = np.asarray(valid_mask, dtype=bool)
    if probs.ndim != 3 or probs.shape[2] != len(class_names):
        raise AggregationError("probabilities must be HxWxC with matching classes")
    if probs.shape[:2] != valid.shape:
        raise AggregationError("probabilities and valid_mask shapes differ")
    if buildings.crs is None:
        raise AggregationError("building footprints must define a CRS")
    if buildings.crs.to_string() != raster_crs:
        raise AggregationError(
            f"CRS_MISMATCH: footprints={buildings.crs.to_string()} raster={raster_crs}"
        )
    if building_id_field not in buildings.columns:
        raise AggregationError(f"missing building ID field {building_id_field}")
    if buildings[building_id_field].duplicated().any():
        duplicates = buildings.loc[
            buildings[building_id_field].duplicated(), building_id_field
        ].astype(str).tolist()
        raise AggregationError(f"DUPLICATE_BUILDING_ID: {duplicates[:10]}")

    records = []
    geometry = []
    height, width = valid.shape
    for _, row in buildings.iterrows():
        building_id = str(row[building_id_field])
        footprint = row.geometry
        if footprint is None or footprint.is_empty:
            raise AggregationError(f"EMPTY_GEOMETRY: {building_id}")
        inside = rasterio.features.geometry_mask(
            [shape(footprint.__geo_interface__)],
            out_shape=(height, width),
            transform=transform,
            invert=True,
            all_touched=all_touched,
        )
        usable = inside & valid
        prediction = aggregate_probability_scores(
            probs,
            usable,
            confidence_threshold=confidence_threshold,
            class_names=class_names,
            footprint_mask=inside,
        )
        records.append(
            {
                "building_id": building_id,
                "event_id": event_id,
                "damage_class": prediction.damage_class,
                "confidence": prediction.confidence,
                "reason": prediction.reason,
                "source": source,
                "model_name": model_name,
                "model_version": model_version,
                "valid_pixel_count": prediction.valid_pixel_count,
                "valid_pixel_fraction": prediction.valid_pixel_fraction,
                "aggregation_method": "mean_probability",
            }
        )
        geometry.append(footprint)
    return gpd.GeoDataFrame(records, geometry=geometry, crs=buildings.crs)
