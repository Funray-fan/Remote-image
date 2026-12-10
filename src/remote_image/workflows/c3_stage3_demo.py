"""Produce a small, explicitly synthetic Stage 3 handoff for C3 display testing."""

import json
from datetime import datetime, timezone
from os.path import relpath
from pathlib import Path

from remote_image.core.contracts import (
    DecisionComparison, DecisionResult, DecisionSnapshot, LayerManifest, MapLayerSpec,
    NetworkReport, OrthomosaicQualityReport, PipelineRunResult, RasterAsset, ResultMeta,
    ReviewQAReport, ReviewResult, RouteResult,
)
from remote_image.core.serialization import to_payload


def write_stage3_demo(
    directory: Path, image: Path, *,
    event: str = "synthetic-stage3", study_area: str = "synthetic-study-area",
) -> Path:
    as_of = datetime(2026, 1, 2, tzinfo=timezone.utc)
    warning = "合成功能样例。路线与分数为预设数据，仅用于展示验证。"
    meta = ResultMeta("2.0", event, study_area, ("synthetic-image",), "c3-display-fixture",
                      "1", {"synthetic": True, "as_of": as_of.isoformat()}, as_of, (warning,))

    def write(name, value):
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = value if isinstance(value, dict) else to_payload(value)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return Path(name)

    def feature(kind, coords, **properties):
        return {"type": "Feature", "geometry": {"type": kind, "coordinates": coords},
                "properties": {"event_id": event, **properties}}

    def vector(name, *features):
        return write(name, {"type": "FeatureCollection", "features": features})

    base = (116.005, 39.916)
    shelter = (116.024, 39.927)
    target = (116.031, 39.916)
    alternate = (base, (116.013, 39.924), shelter)
    direct = (base, target)
    roads = vector("road_graph.geojson",
                   feature("LineString", alternate, edge_id="edge-a", status="unknown"),
                   feature("LineString", direct, edge_id="edge-b", status="unknown"))
    effective = vector("effective_road_states.geojson",
                       feature("LineString", alternate, edge_id="edge-a", status="open", confirmation="confirmed"),
                       feature("LineString", direct, edge_id="edge-b", status="blocked", confirmation="confirmed"))
    points = vector("rescue_points.geojson",
                    feature("Point", base, point_id="base", point_type="rescue_base", name="救援点 A"),
                    feature("Point", shelter, point_id="shelter", point_type="shelter", name="安置点 B"),
                    feature("Point", target, point_id="target", point_type="target", name="待援点 C"))
    manifest = LayerManifest(event, (
        MapLayerSpec("road_graph", event, "vector", roads, "EPSG:4326", (), "基线路网",
                     {"color": "#475569"}),
        MapLayerSpec("effective_road_states", event, "vector", effective, "EPSG:4326", (), "核查后道路状态",
                     {"color_property": "status",
                      "palette": {"blocked": "#b91c1c", "open": "#15803d", "unknown": "#a16207"}}),
        MapLayerSpec("rescue_points", event, "vector", points, "EPSG:4326", (), "救援点与目标",
                     {"color": "#1e293b"}),
    ))
    review_props = {
        "source": "合成核查", "reviewer_id": "fixture", "evidence_uri": "fixture:stage3",
        "reviewed_at": "2026-01-01T10:00:00+00:00", "notes": "预设核查记录",
    }
    review = vector("review_result.geojson",
                    feature("LineString", direct, object_type="road", object_id="edge-b",
                            review_status="reviewed", expires_at="2026-01-03T00:00:00+00:00",
                            road_status="blocked", damage_class=None, confirmation="confirmed", **review_props),
                    feature("LineString", alternate, object_type="road", object_id="edge-a",
                            review_status="reviewed", expires_at="2026-01-03T00:00:00+00:00",
                            road_status="open", damage_class=None, confirmation="confirmed", **review_props),
                    feature("Point", (116.012, 39.917), object_type="building", object_id="B-1",
                            review_status="cannot_determine", damage_class=None, road_status=None,
                            confirmation="unconfirmed", **review_props),
                    feature("Point", (116.016, 39.918), object_type="building", object_id="B-2",
                            review_status="reviewed", expires_at="2026-01-02T00:00:00+00:00",
                            damage_class="major-damage", road_status=None, confirmation="confirmed", **review_props),
                    feature("Point", (116.020, 39.920), object_type="building", object_id="B-3",
                            review_status="pending", damage_class=None, road_status=None,
                            confirmation="unconfirmed"))
    assets = {
        "layer_manifest": write("layer_manifest.json", manifest),
        "orthomosaic_asset": write("orthomosaic_asset.json", RasterAsset(
            "synthetic-image", Path(relpath(image, directory)), None, "阶段二合成 RGB 影像", "EPSG:3857",
            source_type="satellite",
            bands=("red", "green", "blue"), is_substitute=True, quality_notes="绝对定位精度未知",
        )),
        "review_result": write("review_result.json", ReviewResult({"review_layer": review}, meta)),
    }
    snapshots = {}
    for phase in ("before", "after"):
        after = phase == "after"
        routes = vector(f"{phase}/routes.geojson", feature(
            "LineString", alternate, route_id="candidate-1", from_id="base", to_id="shelter",
            cost=2100 if after else 21000, cost_unit="m", distance_m=2100,
            status="candidate" if after else "provisional", uncertain=not after,
            blocked_edge_ids=["edge-b"] if after else [], unknown_edge_ids=[] if after else ["edge-a"],
        ))
        ring = [(116.025, 39.913), (116.037, 39.913), (116.037, 39.922),
                (116.025, 39.922), (116.025, 39.913)]
        priority = vector(f"{phase}/priority_areas.geojson", feature(
            "Polygon", [ring], area_id="r0-c0", score=1.0,
            score_components={"damage": None, "population": None, "access": 1.0},
            coverage={"evaluated_goals": 1, "population": None}, weights_used={"access": 1.0},
            reason="待援点 C 不可达。缺少可用人口与建筑灾损分项。",
        ))
        route_result = RouteResult(meta, Path(routes.name), 1, (("base", "target"),), int(not after), "distance")
        assets[f"{phase}_route_result"] = write(f"{phase}/route_result.json", route_result)
        summary = write(f"{phase}/summary.json", {
            "event_id": event, "created_at": as_of.isoformat(), "synthetic": True,
            "warnings": [warning], "metrics": {"route_count": 1, "area_count": 1},
            "data_gaps": ["人口数据", "独立正射检查点"],
        })
        descriptor = write(f"{phase}/decision_result.json", DecisionResult(
            {"routes": Path(routes.name), "priority_areas": Path(priority.name), "summary": Path(summary.name)}, meta,
        ))
        snapshots[phase] = DecisionSnapshot(phase, descriptor, 0, 1, 2100, 1.2,
                                            0 if after else 2100, {"population": None})
    assets["decision_comparison"] = write("decision_comparison.json", DecisionComparison(
        event, snapshots["before"], snapshots["after"], True, (("base", "shelter"),), (), (), (warning,),
    ))
    reports = {
        "ortho_quality": write("ortho_quality.json", OrthomosaicQualityReport(
            status="warning", metrics={"absolute_rmse_m": None, "coverage": None, "control_source": "none"},
            warnings=("无独立检查点，绝对定位精度未知。",),
        )),
        "review_qa": write("review_qa.json", ReviewQAReport(status="pass", warnings=(warning,))),
        "network_report": write("network_report.json", NetworkReport(status="warning", warnings=(warning,))),
    }
    return directory / write("run_summary.json", PipelineRunResult(
        "c3-stage3-demo", "partial", event, "stage3", assets, reports, as_of, as_of, (warning,),
    ))
