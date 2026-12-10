import json
from dataclasses import replace
from pathlib import Path
from shutil import copyfile

import pytest

from remote_image.core.contracts import DecisionResult, LayerManifest, MapLayerSpec, ReviewResult, StudyArea
from remote_image.core.serialization import from_payload
from remote_image.modules.visualization.interfaces import (
    load_layers, query_feature, render_map, render_priority_areas, render_review_layer, render_routes,
)
from remote_image.modules.visualization.stage3 import VisualizationInputError, load_stage3_case
from remote_image.workflows.c3_stage3_demo import write_stage3_demo
from remote_image.workflows.stage3 import load_stage3_config, run_stage3


ROOT = Path(__file__).resolve().parents[3]


def test_c1_stage3_run_loads_both_map_snapshots():
    pytest.importorskip("rasterio")
    from tempfile import TemporaryDirectory

    work = ROOT / "work"
    work.mkdir(exist_ok=True)
    config = load_stage3_config(ROOT / "configs/c1-stage3.example.json")
    with TemporaryDirectory(dir=work) as folder:
        result = run_stage3(replace(config, output_dir=Path(folder)))
        assert result.status == "partial"
        case = load_stage3_case(ROOT / result.artifacts["summary"], ROOT)
        before, after = case.maps["before"], case.maps["after"]
        assert case.synthetic and case.orthomosaic.is_substitute
        assert case.orthomosaic.source_type == "satellite"
        assert case.reports["road_state_update"]["metrics"]["accepted_count"] == 2
        assert case.reports["ortho_quality"]["metrics"]["absolute_rmse_m"] is None
        assert before.state.route_summary["uncertain_count"] == 1
        assert after.state.route_summary["uncertain_count"] == 0
        assert after.state.route_summary["unreachable_pairs"] == [["base", "target"]]
        for phase in (before, after):
            assert "data:image/png;base64," in phase.markup()
            assert query_feature(case.run.event_id, f"{phase.map_id}:review", "building:B-2").properties[
                "display_status"
            ] == "expired"
        assert "effective_road_states" not in {layer.id.split(":")[1] for layer in before.state.layers}
        assert query_feature(case.run.event_id, f"{after.map_id}:effective_road_states", "edge-b").properties[
            "status"
        ] == "blocked"

        payload = json.loads((ROOT / result.artifacts["summary"]).read_text(encoding="utf-8"))
        del payload["artifacts"]["layer_manifest"]
        (ROOT / result.artifacts["summary"]).write_text(json.dumps(payload), encoding="utf-8")
        without_map = load_stage3_case(ROOT / result.artifacts["summary"], ROOT)
        assert "data:image/png;base64," in without_map.maps["before"].markup()
        assert any(layer.id.endswith(":effective_road_states") for layer in without_map.maps["after"].state.layers)


@pytest.fixture
def stage3_run(tmp_path):
    image = tmp_path / "ortho.tif"
    copyfile(ROOT / "tests/fixtures/stage2_synthetic/optical_post.tif", image)
    return write_stage3_demo(tmp_path, image)


def test_offline_handoff_and_snapshot_queries(stage3_run):
    case = load_stage3_case(stage3_run, stage3_run.parent)
    before, after = case.maps["before"], case.maps["after"]
    event = case.run.event_id
    assert case.synthetic and case.orthomosaic.is_substitute
    assert case.comparison.before.confirmed_blocked_crossings == 0
    assert not any(layer.id.endswith(":effective_road_states") for layer in before.state.layers)
    assert query_feature(event, f"{after.map_id}:effective_road_states", "edge-b").properties["status"] == "blocked"
    assert query_feature(event, f"{after.map_id}:rescue_points", "target").properties["point_type"] == "target"
    assert query_feature(event, f"{before.map_id}:routes", "candidate-1").properties["cost"] == 21000
    assert query_feature(event, f"{after.map_id}:routes", "candidate-1").properties["blocked_edge_ids"] == ["edge-b"]
    assert after.state.route_summary["unreachable_pairs"] == [["base", "target"]]
    assert after.state.summary["data_gaps"]
    assert case.reports["ortho_quality"]["metrics"]["absolute_rmse_m"] is None
    for feature_id, status in (
        ("road:edge-b", "reviewed"), ("building:B-1", "cannot_determine"),
        ("building:B-2", "expired"), ("building:B-3", "pending"),
    ):
        record = query_feature(event, f"{after.map_id}:review", feature_id)
        assert record.properties["display_status"] == status
    grid = query_feature(event, f"{after.map_id}:priority", "r0-c0")
    assert grid.properties["score_components"]["population"] is None
    assert grid.properties["weights_used"] == {"access": 1.0}
    with pytest.raises(VisualizationInputError, match="事件不一致"):
        query_feature("different-event", f"{after.map_id}:routes", "candidate-1")
    pytest.importorskip("rasterio")
    markup = after.markup()
    assert "data:image/png;base64," in markup
    assert 'data-feature-id="target"' in markup
    assert 'stroke="#b91c1c"' in markup


def test_handoff_rejects_cross_event_comparison_and_escaping_path(stage3_run):
    root = stage3_run.parent
    path = root / "decision_comparison.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**data, "event_id": "other"}), encoding="utf-8")
    with pytest.raises(VisualizationInputError, match="事件不一致"):
        load_stage3_case(stage3_run, root)
    data["after"]["decision_result_path"] = "../outside.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(VisualizationInputError, match="允许的数据目录"):
        load_stage3_case(stage3_run, root)


def test_gpkg_structured_properties_and_explicit_table(stage3_run):
    gpd = pytest.importorskip("geopandas")
    shapely = pytest.importorskip("shapely.geometry")
    import pandas as pd

    root = stage3_run.parent
    gpkg = root / "stage3.gpkg"
    gpd.GeoDataFrame(
        [{"edge_id": "selected-edge", "status": "blocked"}],
        geometry=[shapely.LineString([(116, 39.9), (116.01, 39.9)])], crs="EPSG:4326",
    ).to_crs("EPSG:3857").to_file(gpkg, layer="edge_states")
    area_path = root / "priority.gpkg"
    gpd.GeoDataFrame(
        [{"area_id": "A", "score": None, "score_components": '{"population":null}',
          "weights_used": "{}", "coverage": '{"population":null}', "reason": "缺少人口数据"}],
        geometry=[shapely.box(116, 39.9, 116.01, 39.91)], crs="EPSG:4326",
    ).to_crs("EPSG:3857").to_file(area_path)
    descriptor = root / "after/decision_result.json"
    result = from_payload(DecisionResult, json.loads(descriptor.read_text(encoding="utf-8")))
    spec = MapLayerSpec("network", result.meta.event_id, "vector", gpkg, "EPSG:3857", (), "路网",
                        {"source_layer": "edge_states"})
    handle = render_map(load_layers(LayerManifest(spec.event_id, (spec,))),
                        StudyArea(result.meta.study_area_id, ""), "EPSG:3857", 256)
    result = replace(result, artifacts={"priority_areas": area_path, "routes": descriptor.parent / "routes.geojson"})
    layer = render_priority_areas(result, handle)
    feature = query_feature(spec.event_id, layer, "A")
    assert feature.properties["score"] is None
    assert feature.properties["score_display_band"] == "unknown"
    assert feature.properties["score_components"] == {"population": None}
    assert query_feature(spec.event_id, f"{handle.map_id}:network", "selected-edge").properties["status"] == "blocked"
    assert render_routes(result, handle).endswith(":routes")
    review_path = root / "review.gpkg"
    gpd.GeoDataFrame(
        {"object_type": ["building", "building"], "object_id": ["expired", "pending"],
         "review_status": ["reviewed", "pending"],
         "expires_at": pd.to_datetime(["2026-01-01T00:00:00Z", None])},
        geometry=[shapely.Point(116, 39.9), shapely.Point(116.01, 39.91)], crs="EPSG:4326",
    ).to_file(review_path)
    layer = render_review_layer(ReviewResult({"review_layer": review_path}, result.meta), handle)
    assert query_feature(spec.event_id, layer, "building:expired").properties["display_status"] == "expired"
    assert query_feature(spec.event_id, layer, "building:pending").properties["expires_at"] is None
