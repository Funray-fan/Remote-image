"""Audit the actual edge sequences, including all proposed alternatives."""
import json
import math
from pathlib import Path
from statistics import mean

import geopandas as gpd

from remote_image.core.contracts import DecisionComparison, DecisionResult, DecisionSnapshot, RouteOptions
from .stage3 import _time


def _signature(frame, fields):
    return (frame.crs, sorted(tuple(str(row[k]) for k in fields) + (row.geometry.wkb,)
                              for _, row in frame.iterrows()))


def _audit(result, options):
    files = result.artifacts
    edges = gpd.read_file(files["road_network"]).set_index("edge_id", drop=False, verify_integrity=True)
    points = gpd.read_file(files["rescue_points"])
    routes = gpd.read_file(files["routes"])
    grid = gpd.read_file(files["priority_areas"])
    meta = result.meta
    params = meta.parameters
    topology = _signature(edges, ["edge_id", "from_node", "to_node", "one_way", "speed_kmh", "length_m"])
    fixed_grid = _signature(grid, ["grid_id"] + [k for k in ("fixed_inputs",) if k in grid])
    fixed = (meta.study_area_id, meta.input_asset_ids, meta.method, meta.method_version, topology,
             _signature(points, ["point_id", "point_type"]), fixed_grid,
             {k: v for k, v in params.items() if k not in {"route_result", "base_inputs"}},
             {k: v for k, v in params.get("route_result", {}).items()
              if k not in {"route_count", "uncertain_count", "unreachable_pairs"}})
    lengths = {}
    crossings = 0
    unknown = 0.0
    for route in routes.itertuples():
        pair = (route.start_id, route.goal_id)
        if pair[0] not in options.start_ids or pair[1] not in options.goal_ids:
            raise ValueError("Unexpected endpoint pair")
        distance = 0.0
        for key in json.loads(route.edge_ids):
            edge = edges.loc[key]
            observed, expires = _time(edge.get("observed_at")), _time(edge.get("expires_at"))
            current = (observed is None or observed <= options.as_of) and (expires is None or expires > options.as_of)
            if current and edge.confirmation == "confirmed" and edge.status == "blocked":
                crossings += 1
            elif not (current and edge.confirmation == "confirmed" and edge.status == "open"):
                if route.rank == 1:
                    unknown += float(edge.length_m)
            distance += float(edge.length_m)
        if not math.isclose(distance, route.length_m, abs_tol=1e-5):
            raise ValueError("Route length disagrees with edge sequence")
        if route.rank == 1:
            if pair in lengths:
                raise ValueError("Duplicate primary route")
            lengths[pair] = distance
    path = (Path(files["decision_result"]) if "decision_result" in files else
            Path(files["metadata"]).with_name("decision_result.json"))
    return fixed, lengths, crossings, unknown, path


def compare_decisions(before: DecisionResult, after: DecisionResult, before_options: RouteOptions,
                      after_options: RouteOptions) -> DecisionComparison:
    """Compare rank-one routes. A ratio of 1 refers to the original route length."""
    if before.meta.event_id != after.meta.event_id:
        raise ValueError("Different events")
    a, b = _audit(before, before_options), _audit(after, after_options)
    match = before_options == after_options and a[0] == b[0]
    pairs = tuple(sorted(a[1].keys() & b[1].keys())) if match else ()
    warnings = []
    if not match:
        warnings.append("固定输入或策略变化，禁止将差异归因于道路核查。")
    elif not pairs:
        warnings.append("无共同可达端点对，距离与绕行比留空。")
    if a[2] or b[2]:
        warnings.append("候选路线穿越确认阻断边，验收失败，禁止采用。")

    def snapshot(data, options):
        _, lengths, crossings, unknown, path = data
        ratios = [lengths[k] / a[1][k] for k in pairs if a[1][k] > 0]
        return DecisionSnapshot(f"{path.parent.parent.name}/{path.parent.name}", path, crossings,
            len({goal for _, goal in lengths}), mean(lengths[k] for k in pairs) if pairs else None,
            mean(ratios) if ratios else None, unknown,
            dict(requested_pairs=len(options.start_ids)*len(options.goal_ids),
                 reachable_pairs=len(lengths), comparable_pairs=len(pairs), ratio_pairs=len(ratios)))

    old, new = ({goal for _, goal in data[1]} for data in (a, b))
    return DecisionComparison(before.meta.event_id, snapshot(a, before_options), snapshot(b, after_options),
        match, pairs, tuple(sorted(new-old)) if match else (), tuple(sorted(old-new)) if match else (),
        tuple(warnings))
