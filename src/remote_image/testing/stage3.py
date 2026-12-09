"""Synthetic Stage 3 adapters; these functions do not implement rescue analysis."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from remote_image.core.contracts import (
    CheckItem,
    DecisionComparison,
    DecisionResult,
    DecisionSnapshot,
    LayerManifest,
    MapLayerSpec,
    OrthomosaicQualityReport,
    QualityReport,
    RasterAsset,
    ResultMeta,
    ReviewResult,
    RoadStateUpdateResult,
    utc_now,
)
from remote_image.workflows.stage3 import OrthophotoHandoff


SYNTHETIC_WARNING = "synthetic interface fixture; not a real Stage 3 disaster result"


def synthetic_orthophoto(
    event_id: str,
    study_area_id: str,
    crs: str,
    output_dir: str | Path,
) -> OrthophotoHandoff:
    folder = Path(output_dir) / "orthophoto"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "ortho.tif"
    path.write_bytes(b"synthetic orthophoto placeholder")
    asset = RasterAsset(
        asset_id="synthetic_uav_orthophoto",
        path=path,
        acquired_at=utc_now(),
        source="synthetic generated fixture",
        coordinate_reference_system=crs,
        pixel_size_m=0.1,
        bands=("R", "G", "B"),
        source_type="uav_orthomosaic",
        is_substitute=False,
        quality_notes="synthetic fixture only",
    )
    report = OrthomosaicQualityReport(
        status="pass",
        checks=(CheckItem("fixture_geometry", "pass", "present", "present", "合成正射仅验证接口"),),
        metrics={"fixture_only": True, "checkpoint_count": 0},
        warnings=(SYNTHETIC_WARNING, "没有独立检查点，绝对定位精度未验证。"),
        artifacts={"orthophoto": path},
    )
    return OrthophotoHandoff(asset=asset, quality_report=report)


def synthetic_review(
    event_id: str,
    study_area_id: str,
    output_dir: str | Path,
) -> ReviewResult:
    folder = Path(output_dir) / "review"
    folder.mkdir(parents=True, exist_ok=True)
    template = folder / "review_template.csv"
    result = folder / "review_result.gpkg"
    qa = folder / "review_qa.json"
    template.write_text("object_id,object_type,review_status\nb-1,building,reviewed\n", encoding="utf-8")
    result.write_bytes(b"synthetic review result")
    qa.write_text(
        json.dumps({
            "schema_version": "2.0",
            "status": "pass",
            "checks": [],
            "metrics": {"fixture_only": True, "reviewed_count": 1, "rejected_count": 0},
            "warnings": [SYNTHETIC_WARNING],
            "artifacts": {"review_result": "review/review_result.gpkg"},
        }, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    meta = _meta(event_id, study_area_id, "synthetic_review_import", "review")
    return ReviewResult(
        artifacts={"review_template": template, "review_result": result, "review_qa": qa},
        meta=meta,
    )


def synthetic_before_decision(
    event_id: str,
    study_area_id: str,
    crs: str,
    output_dir: str | Path,
) -> DecisionResult:
    return _decision(event_id, study_area_id, crs, output_dir, "before")


def synthetic_road_state_update(
    event_id: str,
    output_dir: str | Path,
    review: ReviewResult,
) -> RoadStateUpdateResult:
    assert review.artifacts["review_result"].is_file()
    folder = Path(output_dir) / "road_state"
    folder.mkdir(parents=True, exist_ok=True)
    effective = folder / "effective_road_states.gpkg"
    changes = folder / "road_state_updates.gpkg"
    effective.write_bytes(b"synthetic effective road states")
    changes.write_bytes(b"synthetic road state updates")
    report = QualityReport(
        status="pass",
        checks=(CheckItem("fixture_import", "pass", "valid", "valid", "合成道路状态仅验证接口"),),
        metrics={"fixture_only": True, "accepted_count": 1, "rejected_count": 0},
        warnings=(SYNTHETIC_WARNING,),
        artifacts={"effective_states": effective, "changes": changes},
    )
    return RoadStateUpdateResult(
        effective_states_path=effective,
        changes_path=changes,
        accepted_count=1,
        rejected_count=0,
        as_of=utc_now(),
        report=report,
    )


def synthetic_after_decision(
    event_id: str,
    study_area_id: str,
    crs: str,
    output_dir: str | Path,
    road_state_update: RoadStateUpdateResult,
) -> DecisionResult:
    assert road_state_update.effective_states_path.is_file()
    return _decision(event_id, study_area_id, crs, output_dir, "after")


def synthetic_comparison(
    event_id: str,
    before: DecisionResult,
    after: DecisionResult,
    road_state_update: RoadStateUpdateResult,
    inputs_match: bool = True,
) -> DecisionComparison:
    assert road_state_update.accepted_count == 1
    return DecisionComparison(
        event_id=event_id,
        before=_snapshot("before-run", before, reachable=1, distance=1250.0),
        after=_snapshot("after-run", after, reachable=2, distance=980.0),
        inputs_and_parameters_match=inputs_match,
        comparable_pairs=(("base-1", "shelter-1"),),
        newly_reachable_goal_ids=("shelter-1",),
        newly_unreachable_goal_ids=(),
        warnings=(SYNTHETIC_WARNING, "合成比较不代表真实道路通行收益。"),
    )


def synthetic_map(
    event_id: str,
    crs: str,
    orthophoto: OrthophotoHandoff,
    review: ReviewResult,
    before: DecisionResult,
    after: DecisionResult,
    output_dir: str | Path,
) -> LayerManifest:
    folder = Path(output_dir) / "map"
    folder.mkdir(parents=True, exist_ok=True)
    manifest_path = folder / "layer_manifest.json"
    manifest_path.write_text('{"fixture_only": true}\n', encoding="utf-8")
    layers = (
        MapLayerSpec(
            "orthophoto",
            event_id,
            "raster",
            orthophoto.asset.path,
            crs,
            (orthophoto.asset.asset_id,),
            "重点区正射",
        ),
        MapLayerSpec("review", event_id, "vector", review.artifacts["review_result"], crs, (), "人工核查结果"),
        MapLayerSpec("before-routes", event_id, "vector", before.artifacts["routes"], crs, (), "核查前路线"),
        MapLayerSpec("before-priority", event_id, "vector", before.artifacts["priority_areas"], crs, (), "核查前重点区"),
        MapLayerSpec("after-routes", event_id, "vector", after.artifacts["routes"], crs, (), "核查后路线"),
        MapLayerSpec("after-priority", event_id, "vector", after.artifacts["priority_areas"], crs, (), "核查后重点区"),
    )
    return LayerManifest(event_id=event_id, layers=layers)


def _decision(
    event_id: str,
    study_area_id: str,
    crs: str,
    output_dir: str | Path,
    phase: str,
) -> DecisionResult:
    folder = Path(output_dir) / phase
    folder.mkdir(parents=True, exist_ok=True)
    routes = folder / "routes.gpkg"
    priorities = folder / "priority_areas.gpkg"
    decision_result = folder / "decision_result.json"
    routes.write_bytes(f"synthetic {phase} routes".encode("ascii"))
    priorities.write_bytes(f"synthetic {phase} priorities".encode("ascii"))
    decision_result.write_text(
        json.dumps({"fixture_only": True, "phase": phase, "crs": crs}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    meta = _meta(event_id, study_area_id, "synthetic_decision_engine", phase)
    return DecisionResult(
        artifacts={
            "routes": routes,
            "priority_areas": priorities,
            "decision_result": decision_result,
        },
        meta=meta,
    )


def _snapshot(run_id: str, decision: DecisionResult, *, reachable: int, distance: float) -> DecisionSnapshot:
    return DecisionSnapshot(
        run_id=run_id,
        decision_result_path=decision.artifacts["decision_result"],
        confirmed_blocked_crossings=0,
        reachable_goal_count=reachable,
        mean_distance_m=distance,
        mean_detour_ratio=1.0,
        unknown_edge_length_m=0.0,
        coverage={"verified_roads": 1, "total_roads": 1},
    )


def _meta(event_id: str, study_area_id: str, method: str, phase: str) -> ResultMeta:
    observed: datetime = utc_now()
    return ResultMeta(
        schema_version="2.0",
        event_id=event_id,
        study_area_id=study_area_id,
        input_asset_ids=("stage3_synthetic_asset",),
        method=method,
        method_version="1.0",
        parameters={"fixture_only": True, "phase": phase},
        created_at=observed,
        warnings=(SYNTHETIC_WARNING,),
    )
