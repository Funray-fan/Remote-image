"""R2 洪水提取、暴露统计和人工核查接口。"""

from collections.abc import Sequence
from pathlib import Path

from remote_image.core.contracts import (
    ContextLayers, DamageResult, ExposureReport, FloodContext, FloodOptions, FloodRequest,
    FloodResult, PreparedInputs, RasterAsset, ReviewQAReport, ReviewResult,
    ReviewSpec, ReviewTemplate, SpatialQAReport, ThresholdReport,
)


def evaluate_flood_thresholds(inputs: PreparedInputs, candidates: Sequence[FloodOptions], reference: Path | None, output_dir: Path) -> ThresholdReport:
    from .thresholds import evaluate_flood_thresholds as implementation
    return implementation(inputs, candidates, reference, output_dir)


def run_flood_baseline(request: FloodRequest) -> FloodResult:
    from .baseline import run_flood_baseline as implementation
    return implementation(request)


def polygonize_mask(mask_path: Path, ctx: FloodContext, output_path: Path) -> Path:
    from .vectorization import polygonize_mask as implementation
    return implementation(mask_path, ctx, output_path)


def summarize_exposure(flood: FloodResult, layers: ContextLayers, area_crs: str) -> ExposureReport:
    from .exposure import summarize_exposure as implementation
    return implementation(flood, layers, area_crs)


def check_damage_geography(
    result: DamageResult, buildings: Path, tile_index: Path,
    expected_crs: str, match_tolerance_m: float, output_dir: Path,
) -> SpatialQAReport:
    from .damage_geography import check_damage_geography as implementation
    return implementation(result, buildings, tile_index, expected_crs, match_tolerance_m, output_dir)


def create_review_layer(ortho: RasterAsset, buildings: Path, roads: Path | None, spec: ReviewSpec, output_path: Path) -> ReviewTemplate:
    from .review import create_review_layer as implementation
    return implementation(ortho, buildings, roads, spec, output_path)


def ingest_review(review_file: Path, event_id: str, reviewer_id: str) -> ReviewResult:
    from .review import ingest_review as implementation
    return implementation(review_file, event_id, reviewer_id)


def qa_review(review: ReviewResult, ortho: RasterAsset, buildings: Path, roads: Path | None, snap_tolerance_m: float) -> ReviewQAReport:
    from .review import qa_review as implementation
    return implementation(review, ortho, buildings, roads, snap_tolerance_m)


def join_uav_review(buildings: Path, roads: Path | None, review: ReviewResult, snap_tolerance_m: float, output_dir: Path) -> ReviewResult:
    from .review import join_uav_review as implementation
    return implementation(buildings, roads, review, snap_tolerance_m, output_dir)
