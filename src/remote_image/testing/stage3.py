"""Map-ready synthetic inputs for the C1 Stage 3 workflow."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from remote_image.core.contracts import (
    DecisionComparison, DecisionResult, LayerManifest, OrthomosaicQualityReport,
    QualityReport, RasterAsset, ReviewResult, RoadStateUpdateResult,
)
from remote_image.core.serialization import from_payload
from remote_image.workflows.c3_stage3_demo import write_stage3_demo
from remote_image.workflows.stage3 import OrthophotoHandoff


ROOT = Path(__file__).resolve().parents[3]
IMAGE = ROOT / "tests/fixtures/stage2_synthetic/optical_post.tif"
WARNING = "合成核查与道路状态仅用于工程验收。"


def _load(folder: Path, name: str, contract):
    return from_payload(contract, json.loads((folder / name).read_text(encoding="utf-8")))


def synthetic_orthophoto(event_id: str, study_area_id: str, output_dir: Path) -> OrthophotoHandoff:
    folder = output_dir / "fixture"
    write_stage3_demo(folder, IMAGE, event=event_id, study_area=study_area_id)
    asset = _load(folder, "orthomosaic_asset.json", RasterAsset)
    report = _load(folder, "ortho_quality.json", OrthomosaicQualityReport)
    return OrthophotoHandoff(replace(asset, path=(folder / asset.path).resolve()), report)


def synthetic_review(output_dir: Path) -> ReviewResult:
    folder = output_dir / "fixture"
    review = _load(folder, "review_result.json", ReviewResult)
    template = folder / "review_template.csv"
    template.write_text(
        "object_type,object_id,review_status\nroad,edge-a,pending\nroad,edge-b,pending\n"
        "building,B-1,pending\nbuilding,B-2,pending\nbuilding,B-3,pending\n", encoding="utf-8",
    )
    return replace(review, artifacts={
        "review_result": folder / review.artifacts["review_layer"],
        "review_template": template,
        "review_qa": folder / "review_qa.json",
    })


def _decision(folder: Path) -> DecisionResult:
    decision_path = folder / "decision_result.json"
    decision = _load(folder, decision_path.name, DecisionResult)
    artifacts = {key: folder / path for key, path in decision.artifacts.items()}
    artifacts.update(decision_result=decision_path, route_result=folder / "route_result.json")
    return replace(decision, artifacts=artifacts)


def synthetic_before_decision(output_dir: Path) -> DecisionResult:
    return _decision(output_dir / "fixture" / "before")


def synthetic_road_state_update(output_dir: Path, review: ReviewResult) -> RoadStateUpdateResult:
    folder = output_dir / "fixture"
    effective = folder / "effective_road_states.geojson"
    features = json.loads(effective.read_text(encoding="utf-8"))
    for feature in features["features"]:
        feature["properties"]["previous_status"] = "unknown"
    changes = folder / "road_state_updates.geojson"
    changes.write_text(json.dumps(features, ensure_ascii=False) + "\n", encoding="utf-8")
    count = len(features["features"])
    report = QualityReport(
        status="warning", metrics={"accepted_count": count, "fixture_only": True},
        warnings=(WARNING,), artifacts={"effective_states": effective, "changes": changes},
    )
    as_of = datetime.fromisoformat(review.meta.parameters["as_of"])
    return RoadStateUpdateResult(effective, changes, count, 0, as_of, report)


def synthetic_after_decision(output_dir: Path, road_state_update: RoadStateUpdateResult) -> DecisionResult:
    if not road_state_update.effective_states_path.is_file():
        raise FileNotFoundError(road_state_update.effective_states_path)
    return _decision(output_dir / "fixture" / "after")


def synthetic_comparison(
    before: DecisionResult, after: DecisionResult, inputs_match: bool = True,
) -> DecisionComparison:
    path = before.artifacts["decision_result"]
    comparison = _load(path.parent.parent, "decision_comparison.json", DecisionComparison)
    return replace(
        comparison,
        before=replace(comparison.before, decision_result_path=path),
        after=replace(comparison.after, decision_result_path=after.artifacts["decision_result"]),
        inputs_and_parameters_match=inputs_match,
    )


def synthetic_map(output_dir: Path) -> LayerManifest:
    folder = output_dir / "fixture"
    manifest = _load(folder, "layer_manifest.json", LayerManifest)
    return replace(manifest, layers=tuple(replace(layer, path=folder / layer.path) for layer in manifest.layers))
