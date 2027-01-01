"""Controlled closure experiment on a small OSM subgraph. No observed road states."""
import argparse
import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import geopandas as gpd
from shapely.geometry import Point, box

from remote_image.core.contracts import (
    DecisionRequest, DecisionResult, NetworkSpec, PrioritySpec, ResultMeta, ReviewResult,
    RouteOptions, StudyArea,
)
from remote_image.core.serialization import to_payload
from remote_image.core.validation import validate_contract
from remote_image.modules.decision.interfaces import (
    build_road_graph, plan_routes, rank_priority_areas, update_road_states,
)
from remote_image.modules.decision.stage4 import compare_decisions


def bundle(request, directory, assembler=None):
    directory.mkdir(parents=True)
    routes = plan_routes(request)
    priority = rank_priority_areas(request, routes)
    if assembler:
        result = assembler(routes, priority, request.road_network, request.rescue_points, directory)
    else:
        result = DecisionResult(dict(routes=routes.routes_path, priority_areas=priority.priority_areas_path,
            road_network=request.road_network, rescue_points=request.rescue_points,
            metadata=directory/"decision_metadata.json"), routes.meta)
        result.artifacts["metadata"].write_text(json.dumps(to_payload(routes.meta)), encoding="utf8")
    (directory/"decision_result.json").write_text(json.dumps(to_payload(result), indent=2), encoding="utf8")
    return result


def run(roads, root, assembler=None, *, direct_id=None, start=None):
    root.mkdir(parents=True, exist_ok=False)
    roads = roads.to_crs(32650).sort_values("id")
    roads["state"], roads["confirmation"] = "open", "confirmed"
    roads.to_file(root/"simulation.gpkg")
    crs = "EPSG:32650"
    graph = build_road_graph(root/"simulation.gpkg", NetworkSpec(crs, "id", None, None, .1, 30, (), "state"))
    edges = gpd.read_file(graph.edges_path).sort_values("length_m")
    direct = edges.iloc[0] if direct_id is None else edges.set_index("edge_id").loc[direct_id]
    a, b = direct.geometry.coords[0], direct.geometry.coords[-1]
    points = gpd.GeoDataFrame(dict(point_id=["base", "goal"], point_type=["rescue_base", "target"]),
                              geometry=[Point(start or a), Point(b)], crs=crs)
    points.to_file(root/"points.gpkg")
    now = datetime(2026, 12, 31, tzinfo=timezone.utc)
    area = StudyArea("cycle", box(*roads.total_bounds).buffer(5).envelope.wkt, crs)
    options = RouteOptions(("base",), ("goal",), now)
    request = DecisionRequest("sim-closure", area, graph.edges_path, root/"points.gpkg",
                              options, PrioritySpec(crs, 100))
    before = bundle(request, root/"before", assembler)
    outcomes = {}
    for name, blocked in [("detour", edges.loc[[direct.name]] if direct_id is None else edges[edges.edge_id == direct_id]),
                          ("isolated", edges[(edges.from_node == direct.from_node) |
                                             (edges.to_node == direct.from_node)])]:
        records = blocked[["edge_id", "geometry"]].copy()
        records = records.assign(event_id=request.event_id, road_status="blocked", confirmation="confirmed",
            reviewer_id="sim", reviewed_at=now.isoformat(), evidence_uri="simulation:"+name, source="simulation")
        path = root/(name+".gpkg")
        records.to_file(path)
        meta = ResultMeta("2.0", request.event_id, area.identifier, (), "simulation", "1")
        review = ReviewResult({"road_state_updates": path}, meta)
        update = update_road_states(graph.edges_path, review, now, root/(name+"_states.gpkg"))
        if update.accepted_count != len(records):
            raise ValueError("Missing closure")
        after = bundle(replace(request, road_network=update.effective_states_path), root/name, assembler)
        result = compare_decisions(before, after, options, options)
        validate_contract(result)
        if not result.inputs_and_parameters_match or result.after.confirmed_blocked_crossings:
            raise ValueError("Invalid comparison")
        if result.after.reachable_goal_count != int(name == "detour"):
            raise ValueError("Unexpected reachability")
        outcomes[name] = result
        print(name, list(records.edge_id), result.before.mean_distance_m, result.after.mean_distance_m,
              result.after.mean_detour_ratio, result.newly_unreachable_goal_ids)
    (root/"comparison.json").write_text(json.dumps({k: to_payload(v) for k,v in outcomes.items()},
                                                 indent=2), encoding="utf8")
    return outcomes


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--roads", type=Path, default=Path("data/zhuozhou/raw_roads.geojson"))
    parser.add_argument("--out", type=Path, required=True, help="New directory")
    parser.add_argument("--c1", action="store_true", help="Use C1 stage 4 bundle if integrated")
    args = parser.parse_args()
    assembler = None
    if args.c1:
        from remote_image.workflows.stage4 import assemble_decision as assembler
    source = gpd.read_file(args.roads)
    subset = source[source.osm_id.isin([879606558, 879606556, 879606560, 879606559])]
    if len(subset) != 4:
        raise ValueError("Expected the four frozen OSM ways")
    run(subset[["osm_id", "geometry"]].rename(columns={"osm_id": "id"}), args.out, assembler)
