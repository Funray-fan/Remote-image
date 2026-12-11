import tempfile
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import LineString, Point

from remote_image.core.contracts import (
    DecisionRequest, NetworkSpec, OrthomosaicRequest, PrioritySpec, RasterAsset,
    ResultMeta, ReviewResult, RouteOptions, StudyArea,
)
from remote_image.core.validation import validate_contract
from remote_image.modules.decision.interfaces import (
    build_road_graph, plan_routes, rank_priority_areas, update_road_states,
)
from remote_image.modules.uav.interfaces import build_orthomosaic, check_orthomosaic


def test_routes_reviews_and_priority():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        roads = gpd.GeoDataFrame({
            "id": ["ab", "bc", "ad", "dc"],
            "state": ["open"]*4, "confirmation": ["confirmed"]*4,
            "geometry": [LineString([(0,0),(100,0)]), LineString([(100,0),(200,0)]),
                         LineString([(0,0),(100,100)]), LineString([(100,100),(200,0)])],
        }, crs=32650)
        path = root/"roads.gpkg"
        roads.to_file(path)
        spec = NetworkSpec("EPSG:32650", "id", None, None, 1, 30, (), "state")
        graph = build_road_graph(path, spec)
        validate_contract(graph)
        points = gpd.GeoDataFrame({"point_id": ["base", "target"], "point_type": ["rescue_base", "target"],
            "geometry": [Point(0,0), Point(200,0)]}, crs=32650)
        point_path = root/"points.gpkg"
        points.to_file(point_path)
        now = datetime.now(timezone.utc)
        area = StudyArea("area", "POLYGON ((-10 -10,210 -10,210 110,-10 110,-10 -10))", "EPSG:32650")
        request = DecisionRequest("event", area, graph.edges_path, point_path,
            RouteOptions(("base",), ("target",), now), PrioritySpec("EPSG:32650", 100))
        before = plan_routes(request)
        validate_contract(before)
        assert gpd.read_file(before.routes_path).iloc[0].length_m == 200
        review_path = root/"review.gpkg"
        reviews = gpd.GeoDataFrame({
            "edge_id": ["bc:0", "ad:0", "missing:0"], "event_id": ["event"]*3,
            "road_status": ["blocked"]*3, "confirmation": ["confirmed"]*3,
            "reviewed_at": [now.isoformat()]*3,
            "expires_at": [(now+timedelta(days=1)).isoformat(), (now-timedelta(days=1)).isoformat(), (now+timedelta(days=1)).isoformat()],
            "reviewer_id": ["reviewer"]*3, "evidence_uri": ["photo:1"]*3,
            "geometry": [LineString([(100,0),(200,0)])]*3,
        }, crs=32650)
        reviews.to_file(review_path)
        meta = ResultMeta("2.0", "event", "area", (), "review", "1")
        update = update_road_states(graph.edges_path, ReviewResult({"road_state_updates": review_path}, meta), now, root/"effective.gpkg")
        validate_contract(update)
        assert (update.accepted_count, update.rejected_count) == (1,2)
        after = plan_routes(replace(request, road_network=update.effective_states_path))
        route = gpd.read_file(after.routes_path).iloc[0]
        assert route.length_m > 200 and "bc:0" not in route.edge_ids
        priorities = rank_priority_areas(request, after)
        validate_contract(priorities)
        assert priorities.area_count > 0
        cells = gpd.read_file(priorities.priority_areas_path)
        assert cells.missing_components.str.contains("population").all()
        unknown = gpd.read_file(graph.edges_path)
        unknown["confirmation"] = "unconfirmed"
        unknown_path = root/"unknown.gpkg"
        unknown.to_file(unknown_path)
        excluded = plan_routes(replace(request, road_network=unknown_path))
        assert excluded.unreachable_pairs == (("base","target"),)
        penalized = plan_routes(replace(request, road_network=unknown_path,
            route_options=replace(request.route_options, unknown_policy="penalize")))
        assert penalized.uncertain_count == 1
        assert gpd.read_file(penalized.routes_path).iloc[0].cost == 2000
        directed = gpd.read_file(graph.edges_path)
        directed["one_way"] = True
        directed_path = root/"directed.gpkg"
        directed.to_file(directed_path)
        reverse = plan_routes(replace(request, road_network=directed_path,
            route_options=replace(request.route_options, start_ids=("target",), goal_ids=("base",))))
        assert reverse.unreachable_pairs == (("target","base"),)
        expired = gpd.read_file(graph.edges_path)
        expired["status"] = "blocked"
        expired["expires_at"] = (now-timedelta(days=1)).isoformat()
        expired_path = root/"expired.gpkg"
        expired.to_file(expired_path)
        recovered = plan_routes(replace(request, road_network=expired_path,
            route_options=replace(request.route_options, unknown_policy="penalize")))
        assert recovered.uncertain_count == 1
        records = reviews.copy()
        records["evidence_uri"] = None
        records.to_file(root/"missing_evidence.gpkg")
        rejected = update_road_states(graph.edges_path,
            ReviewResult({"road_state_updates": root/"missing_evidence.gpkg"}, meta),
            now, root/"no_update.gpkg")
        assert rejected.accepted_count == 0


def test_orthophoto_handoff_and_validity():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        source = root/"input/odm_orthophoto/odm_orthophoto.tif"
        source.parent.mkdir(parents=True)
        pixels = np.ones((1,10,10), dtype="uint8")
        pixels[:,0,:] = 0
        with rasterio.open(source, "w", driver="GTiff", width=10, height=10, count=1,
            dtype="uint8", crs=32650, transform=from_origin(0,10,1,1), nodata=0) as dst:
            dst.write(pixels)
        area = StudyArea("area", "POLYGON ((0 0,10 0,10 10,0 10,0 0))", "EPSG:32650")
        asset = build_orthomosaic(OrthomosaicRequest("event", area, root/"input", "unknown", "none", None, root/"output"))
        validate_contract(asset)
        report = check_orthomosaic(asset, None, "EPSG:32650", .8)
        validate_contract(report)
        assert report.metrics["valid_pixel_fraction"] == .9
        assert report.metrics["horizontal_rmse_m"] is None
        assert check_orthomosaic(asset, None, "EPSG:32650", .95).status == "fail"
        assert check_orthomosaic(asset, None, "EPSG:4326", .8).status == "fail"
        checks = root/"checkpoints.csv"
        checks.write_text("reference_x,reference_y,measured_x,measured_y\n0,0,3,4\n", encoding="utf-8")
        assert check_orthomosaic(asset, checks, "EPSG:32650", .8).metrics["horizontal_rmse_m"] == 5
