"""R3 road graph, evidence updates, routes and fixed-grid priorities."""

import hashlib
import json
import math
from datetime import datetime
from itertools import islice
from pathlib import Path
from uuid import uuid4

import geopandas as gpd
import networkx as nx
import numpy as np
import pandas as pd
from pyproj import CRS
from shapely.geometry import LineString, Point, box

from remote_image.core.contracts import (
    PriorityResult, QualityReport, ResultMeta, RoadGraph,
    RoadStateUpdateResult, RouteResult,
)
from remote_image.core.serialization import to_payload
from .stage1 import _load_area, validate_network


def _metric(crs):
    value = CRS.from_user_input(crs)
    if not value.is_projected or any(abs(axis.unit_conversion_factor - 1) > 1e-9 for axis in value.axis_info):
        raise ValueError("Stage 3 requires a projected CRS in metres")


def _save(rows, path, crs, columns):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    frame = gpd.GeoDataFrame(rows, columns=columns, geometry="geometry", crs=crs)
    frame.to_file(path, driver="GPKG")
    return path


def build_road_graph(roads_path, spec):
    _metric(spec.crs)
    report = validate_network(roads_path, spec)
    if report.status == "fail":
        raise ValueError("Road QA failed: " + ", ".join(c.name for c in report.checks if c.status == "fail"))
    roads = gpd.read_file(roads_path)
    nodes, edges = [], []
    buckets = {}
    # Deterministic endpoint snapping, with original source IDs retained.
    def node(coord):
        point = Point(coord)
        size = spec.snap_tolerance_m
        key = (math.floor(coord[0]/size), math.floor(coord[1]/size)) if size else tuple(coord)
        keys = [(key[0]+dx, key[1]+dy) for dx in (-1,0,1) for dy in (-1,0,1)] if size else [key]
        candidates = sorted(index for nearby in keys for index in buckets.get(nearby, []))
        for index in candidates:
            item = nodes[index]
            if item["geometry"].distance(point) <= spec.snap_tolerance_m:
                return item["node_id"], item["geometry"].coords[0]
        identifier = str(len(nodes))
        nodes.append({"node_id": identifier, "geometry": point})
        buckets.setdefault(key, []).append(len(nodes)-1)
        return identifier, coord

    for _, row in roads.sort_values(spec.edge_id_field).iterrows():
        parts = list(row.geometry.geoms) if row.geometry.geom_type == "MultiLineString" else [row.geometry]
        for part_index, line in enumerate(parts):
            coords = list(line.coords)
            start, coords[0] = node(coords[0])
            end, coords[-1] = node(coords[-1])
            geometry = LineString(coords)
            if start == end or geometry.length == 0:
                raise ValueError("Snapping collapses a road segment")
            speed = pd.to_numeric(row.get(spec.speed_field), errors="coerce") if spec.speed_field else float("nan")
            if not math.isfinite(speed) or speed <= 0:
                speed = spec.default_speed_kmh
            raw = row.get(spec.blocked_field) if spec.blocked_field else None
            status = str(raw).lower() if raw is not None else "unknown"
            if status not in {"open", "blocked", "unknown"}:
                raise ValueError("Road state must be open, blocked or unknown")
            source_id = str(row[spec.edge_id_field])
            edges.append(dict(edge_id=f"{source_id}:{part_index}", source_edge_id=source_id,
                from_node=start, to_node=end, one_way=bool(spec.direction_field and str(row[spec.direction_field]) in spec.one_way_values),
                speed_kmh=float(speed), length_m=geometry.length, status=status,
                confirmation=str(row.get("confirmation", "unconfirmed")),
                observed_at=_text(row.get("observed_at")) or None,
                expires_at=_text(row.get("expires_at")) or None, geometry=geometry))
    output = Path(roads_path).parent / ("r3_graph_" + uuid4().hex)
    nodes_path = _save(nodes, output / "nodes.gpkg", spec.crs, ["node_id", "geometry"])
    edges_path = _save(edges, output / "edges.gpkg", spec.crs, list(edges[0]))
    (output / "network_report.json").write_text(json.dumps(to_payload(report), ensure_ascii=False, indent=2), encoding="utf-8")
    return RoadGraph(nodes_path, edges_path, spec.crs, True, len(nodes), len(edges), spec)


def _time(value):
    if value is None or pd.isna(value) or str(value).strip() == "":
        return None
    result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Road state times require a timezone")
    return result


def _text(value):
    return "" if value is None or pd.isna(value) else str(value).strip()


def update_road_states(base_states, review, as_of, output_path):
    if as_of.tzinfo is None:
        raise ValueError("as_of requires a timezone")
    if Path(output_path).absolute() == Path(base_states).absolute() or (
            Path(output_path).exists() and Path(output_path).samefile(base_states)):
        raise ValueError("Cannot overwrite baseline")
    base = gpd.read_file(base_states)
    if base.edge_id.isna().any() or base.edge_id.astype(str).duplicated().any():
        raise ValueError("Base road IDs must be unique")
    path = review.artifacts.get("road_state_updates")
    if path is None:
        raise ValueError("ReviewResult requires road_state_updates")
    updates = gpd.read_file(path)
    id_column = "edge_id" if "edge_id" in updates else "object_id"
    duplicate_ids = set(updates.loc[updates[id_column].astype(str).duplicated(keep=False), id_column].astype(str))
    changes, accepted, rejected = [], 0, 0
    for _, item in updates.iterrows():
        reason = ""
        try:
            observed = _time(item.get("reviewed_at", item.get("observed_at")))
            expires = _time(item.get("expires_at"))
            identifier = str(item.get("edge_id", item.get("object_id", "")))
            matches = base.edge_id.astype(str) == identifier
            if not matches.any() and "source_edge_id" in base:
                matches = base.source_edge_id.astype(str) == identifier
            state = item.get("road_status", item.get("status"))
            valid = (
                item.get("event_id") == review.meta.event_id and matches.any() and identifier not in duplicate_ids
                and item.get("review_status", "reviewed") == "reviewed"
                and item.get("confirmation") == "confirmed"
                and state in {"open", "blocked", "unknown"}
                and observed is not None and observed <= as_of
                and (expires is None or expires > as_of)
                and bool(_text(item.get("evidence_uri")))
                and bool(_text(item.get("reviewer_id")))
            )
            times = [_time(value) for value in base.loc[matches].get("observed_at", [])]
            previous = max((t for t in times if t is not None), default=None)
            valid = valid and (previous is None or observed >= previous)
            if valid:
                for key, value in dict(status=state, confirmation="confirmed", observed_at=observed.isoformat(),
                    expires_at=expires.isoformat() if expires else None, reviewer_id=item["reviewer_id"],
                    evidence_uri=item["evidence_uri"], source=item.get("source", "review")).items():
                    base.loc[matches, key] = value
                accepted += 1
            else:
                reason = "Unknown ID, event, evidence, confirmation, stale or expired review"
                rejected += 1
        except (ValueError, TypeError):
            reason = "Invalid timestamp"
            rejected += 1
        changes.append({**item.to_dict(), "accepted": not bool(reason), "reason": reason})
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    base.to_file(output_path, driver="GPKG")
    change_path = output_path.with_suffix(".changes.csv")
    pd.DataFrame(changes).drop(columns=["geometry"], errors="ignore").to_csv(change_path, index=False)
    report = QualityReport(status="warning" if rejected else "pass",
        metrics={"accepted": accepted, "rejected": rejected})
    return RoadStateUpdateResult(output_path, change_path, accepted, rejected, as_of, report)


def plan_routes(request):
    options = request.route_options
    roads = gpd.read_file(request.road_network)
    _metric(roads.crs)
    required = {"edge_id", "from_node", "to_node", "length_m", "speed_kmh", "status", "confirmation", "one_way"}
    if not required.issubset(roads.columns):
        raise ValueError("road_network must reference build_road_graph edges.gpkg")
    if options.unknown_policy not in {"exclude", "penalize"} or options.cost_mode not in {"distance", "time", "risk_weighted"}:
        raise ValueError("Invalid route policy")
    if options.as_of.tzinfo is None or options.candidate_count < 1 or options.unknown_penalty_factor < 1 or options.risk_multiplier <= 0:
        raise ValueError("Invalid route options")
    points = gpd.read_file(request.rescue_points).to_crs(roads.crs)
    if points.point_id.duplicated().any() or not points.geometry.geom_type.eq("Point").all():
        raise ValueError("Rescue points require unique point IDs and Point geometry")
    points = points.set_index("point_id")
    if roads.empty:
        raise ValueError("Road graph is empty")
    graph, baseline = nx.DiGraph(), nx.DiGraph()
    locations = {}
    blocked_ids = set()
    if request.blocked_roads:
        blocks = gpd.read_file(request.blocked_roads)
        blocked_ids = set(blocks.edge_id.astype(str))
    for _, row in roads.iterrows():
        u, v = str(row.from_node), str(row.to_node)
        locations[u], locations[v] = Point(row.geometry.coords[0]), Point(row.geometry.coords[-1])
        observed, expires = _time(row.get("observed_at")), _time(row.get("expires_at"))
        current = (observed is None or observed <= options.as_of) and (expires is None or expires > options.as_of)
        confirmed = row.confirmation == "confirmed" and current
        blocked = (confirmed and row.status == "blocked") or str(row.edge_id) in blocked_ids
        unknown = not (confirmed and row.status == "open")
        cost = float(row.length_m)
        if options.cost_mode == "time":
            cost /= float(row.speed_kmh) * 1000 / 3600
        elif options.cost_mode == "risk_weighted":
            cost *= options.risk_multiplier if unknown else 1
        if not math.isfinite(cost) or cost <= 0:
            raise ValueError("Route cost must be finite and positive")
        directions = [(u, v, row.geometry)]
        if not row.one_way:
            directions.append((v, u, LineString(list(row.geometry.coords)[::-1])))
        for start, end, geom in directions:
            baseline.add_edge(start, end, weight=min(cost, baseline.get_edge_data(start, end, {}).get("weight", float("inf"))))
            if blocked or (unknown and options.unknown_policy == "exclude"):
                continue
            weight = cost * (options.unknown_penalty_factor if unknown else 1)
            if graph.has_edge(start, end) and graph[start][end]["weight"] <= weight:
                continue
            graph.add_edge(start, end, weight=weight, edge_id=str(row.edge_id), geometry=geom,
                length_m=float(row.length_m), unknown=unknown)
    rows, unreachable = [], []
    for start in options.start_ids:
        for goal in options.goal_ids:
            if start not in points.index or goal not in points.index:
                raise ValueError("Unknown rescue point ID")
            origin = min(locations, key=lambda n: locations[n].distance(points.loc[start].geometry))
            target = min(locations, key=lambda n: locations[n].distance(points.loc[goal].geometry))
            if max(locations[origin].distance(points.loc[start].geometry), locations[target].distance(points.loc[goal].geometry)) > 50:
                raise ValueError("Rescue points more than 50m from graph nodes require manual attachment")
            found = 0
            try:
                for nodes in islice(nx.shortest_simple_paths(graph, origin, target, weight="weight"), options.candidate_count):
                    segments = [graph[a][b] for a, b in zip(nodes, nodes[1:])]
                    cost = sum(edge["weight"] for edge in segments)
                    base_cost = nx.shortest_path_length(baseline, origin, target, weight="weight")
                    if options.max_detour_ratio is not None and base_cost and cost / base_cost > options.max_detour_ratio:
                        continue
                    coords = [coord for edge in segments for coord in edge["geometry"].coords]
                    if not coords:
                        coords = [locations[origin].coords[0]] * 2
                    rows.append(dict(start_id=start, goal_id=goal, rank=found + 1, cost=cost,
                        length_m=sum(e["length_m"] for e in segments),
                        unknown_edges=sum(e["unknown"] for e in segments), blocked_edges=0,
                        edge_ids=json.dumps([e["edge_id"] for e in segments]), geometry=LineString(coords)))
                    found += 1
            except (nx.NetworkXNoPath, nx.NodeNotFound):
                pass
            if not found:
                unreachable.append((start, goal))
    output = Path(request.road_network).parent / ("routes_" + uuid4().hex + ".gpkg")
    _save(rows, output, roads.crs, ["start_id", "goal_id", "rank", "cost", "length_m", "unknown_edges", "blocked_edges", "edge_ids", "geometry"])
    meta = ResultMeta(schema_version="2.0", event_id=request.event_id, study_area_id=request.study_area.identifier,
        input_asset_ids=(), method="r3_dijkstra", method_version="1.0",
        parameters={"route_options": to_payload(options), "point_snap_limit_m": 50},
        warnings=("Graph joins road endpoints only. Validate junctions and grade separation upstream.",))
    return RouteResult(meta, output, len(rows), tuple(unreachable), sum(r["unknown_edges"] > 0 for r in rows), options.cost_mode)


def rank_priority_areas(request, routes):
    spec = request.priority_spec
    _metric(spec.crs)
    if spec.grid_size_m != 1000 or routes.meta.event_id != request.event_id:
        raise ValueError("Priority requires a fixed 1km grid and matching event")
    if set(spec.weights) != {"damage", "population", "access"} or any(not math.isfinite(v) or v < 0 for v in spec.weights.values()):
        raise ValueError("Invalid priority weights")
    area = _load_area(request.study_area).to_crs(spec.crs).geometry.union_all()
    damage = []
    for result in request.damage_results:
        if result.meta.event_id != request.event_id or result.meta.study_area_id != request.study_area.identifier:
            raise ValueError("Damage event mismatch")
        damage.append(gpd.read_file(result.artifacts["damage_vector"]).to_crs(spec.crs))
    buildings = pd.concat(damage) if damage else None
    if buildings is not None and buildings.building_id.astype(str).duplicated().any():
        raise ValueError("Priority input contains duplicate building IDs")
    points = gpd.read_file(request.rescue_points).to_crs(spec.crs)
    if routes.meta.study_area_id != request.study_area.identifier:
        raise ValueError("Route study area mismatch")
    reachable = set(gpd.read_file(routes.routes_path).goal_id)
    if request.population_grid and (not math.isfinite(spec.population_reference) or spec.population_reference <= 0):
        raise ValueError("Population reference must be positive and finite")
    points = points[(points.point_type == "target") & points.point_id.isin(request.route_options.goal_ids)]
    # Assign shared boundaries once, in ascending grid order.
    if buildings is not None:
        buildings = buildings.reset_index(drop=True)
    # Retain fixed settings even when C1 packages only a subset of the metadata.
    digest = hashlib.sha256(json.dumps([to_payload(spec), to_payload(request.route_options)],
                                       sort_keys=True).encode())
    for source in (request.population_grid, request.blocked_roads,
                   *(item.artifacts["damage_vector"] for item in request.damage_results)):
        if source:
            with Path(source).open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024*1024), b""):
                    digest.update(chunk)
        digest.update(b"\0")
    rows, used = [], {}
    xmin, ymin, xmax, ymax = area.bounds
    for x in range(math.floor((xmin-spec.origin_x_m)/1000), math.ceil((xmax-spec.origin_x_m)/1000)):
        for y in range(math.floor((ymin-spec.origin_y_m)/1000), math.ceil((ymax-spec.origin_y_m)/1000)):
            cell = box(spec.origin_x_m+x*1000, spec.origin_y_m+y*1000, spec.origin_x_m+(x+1)*1000, spec.origin_y_m+(y+1)*1000)
            geom = cell.intersection(area)
            if geom.area == 0:
                continue
            values = {}
            if buildings is not None:
                subset = buildings[buildings.geometry.representative_point().covered_by(geom)]
                buildings = buildings.drop(subset.index)
                scores = subset.damage_class.map({"no-damage": 0, "minor-damage": 1/3, "major-damage": 2/3, "destroyed": 1})
                if scores.notna().any():
                    values["damage"] = float(scores.mean())
            goals = points[points.geometry.covered_by(geom)]
            points = points.drop(goals.index)
            if len(goals):
                values["access"] = 1 - float(goals.point_id.isin(reachable).mean())
            if request.population_grid:
                import rasterio
                from rasterio.mask import mask
                from shapely.geometry import mapping
                with rasterio.open(request.population_grid) as src:
                    region = gpd.GeoSeries([geom], crs=spec.crs).to_crs(src.crs)[0]
                    try:
                        population, _ = mask(src, [mapping(region)], crop=True, filled=False, indexes=1)
                    except ValueError:
                        population = None
                    if population is not None and population.count():
                        counts = population.compressed()
                        if not np.isfinite(counts).all() or (counts < 0).any():
                            raise ValueError("Population cells require finite, nonnegative counts")
                        values["population"] = min(1, float(population.sum()) / spec.population_reference)
            weight_sum = sum(spec.weights[k] for k in values)
            weights = {k: spec.weights[k]/weight_sum for k in values} if weight_sum else {}
            identifier = f"{x}:{y}"
            used[identifier] = weights
            rows.append(dict(grid_id=identifier, fixed_inputs=digest.hexdigest(), score=sum(values[k]*weights[k] for k in weights) if weights else None,
                missing_components=",".join(sorted(set(spec.weights)-set(values))),
                coverage_ratio=geom.area / 1e6, components=json.dumps(values), geometry=geom))
    output = Path(routes.routes_path).with_name("priority_" + uuid4().hex + ".gpkg")
    _save(rows, output, spec.crs, ["grid_id", "fixed_inputs", "score", "missing_components", "coverage_ratio", "components", "geometry"])
    meta = ResultMeta(schema_version="2.0", event_id=request.event_id, study_area_id=request.study_area.identifier,
        input_asset_ids=(), method="r3_fixed_grid", method_version="1.0",
        parameters={"priority_spec": to_payload(spec)},
        warnings=("Population raster must contain counts per pixel. Missing components are renormalized and recorded.",))
    return PriorityResult(meta, output, used, ("damage", "population", "access"), len(rows))
