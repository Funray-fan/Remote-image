"""Live R1/R2/R3 handoff for one georeferenced optical chip."""
import csv
import os
import shutil
import json
from dataclasses import replace
from datetime import datetime, timezone
from uuid import uuid4

import geopandas as gpd
import rasterio
from shapely.geometry import box, LineString, Point

from remote_image.core.contracts import (StudyArea, ReviewSpec, NetworkSpec, DecisionRequest,
                                         PrioritySpec, RouteOptions)
from remote_image.core.serialization import to_payload
from remote_image.core.model_manifest import load_model_manifest
from remote_image.modules.data.ortho import register_stage3_ortho
from remote_image.modules.uav.interfaces import check_orthomosaic
from remote_image.modules.damage.interfaces import check_applicability
from remote_image.modules.flood.interfaces import create_review_layer, ingest_review, join_uav_review
from remote_image.modules.decision.interfaces import (build_road_graph, update_road_states,
                                                      plan_routes, rank_priority_areas)


def prepare_review(root, damage, post, roads=None, points=None, ortho=None):
    params = damage.meta.parameters
    if params["pixel_only"]:
        raise ValueError("普通图片无地理定位，无法计算路线。")
    demo = params["sample"]
    if not demo and (not roads or not points):
        raise ValueError("请提供同一区域的道路和救援点。")
    folder = damage.artifacts["damage_vector"].parents[2]/"stage3"/uuid4().hex[:12]
    folder.mkdir(parents=True)
    event = damage.meta.event_id
    with rasterio.open(post) as src:
        boundary = gpd.GeoDataFrame(geometry=[box(*src.bounds)],crs=src.crs)
    crs = boundary.estimate_utm_crs().to_string()
    boundary = boundary.to_crs(crs)
    boundary.to_file(folder/"area.gpkg")
    area = StudyArea(damage.meta.study_area_id,str(folder/"area.gpkg"),crs)
    if ortho:
        with rasterio.open(ortho, driver="GTiff") as src:
            if not src.crs or src.count!=3 or set(src.dtypes)!={"uint8"}:
                raise ValueError("请输入带坐标的 8 位 RGB 正射 GeoTIFF。")
    bundle = register_stage3_ortho(event_id=event, ortho_path=ortho or post, study_area=area,
        target_crs=crs,output_dir=folder/"registered",source="synthetic" if demo else "local",
        license_id="unverified",source_type="uav_orthomosaic" if ortho else "satellite",
        is_substitute=not ortho or demo)
    asset = bundle.ortho_asset
    quality = check_orthomosaic(asset,None,crs,.8)
    if bundle.report.status=="fail" or quality.status=="fail":
        raise ValueError("正射裁切或有效像元检查失败，请检查覆盖范围。")
    manifest = load_model_manifest(root/"models/manifests/damage-two-stage-hierarchical-r50-v2.json", project_root=root)
    gate = check_applicability(manifest,asset)
    for name,report in [("quality",quality),("applicability",gate)]:
        (folder/f"{name}.json").write_text(json.dumps(to_payload(report),ensure_ascii=False),encoding="utf-8")
    buildings = folder/"buildings.gpkg"
    gpd.read_file(damage.artifacts["damage_vector"]).to_crs(crs).to_file(buildings)
    if demo:
        x,y = boundary.geometry[0].centroid.coords[0]
        a,b,c,d = (x-20,y),(x,y),(x+20,y),(x,y+15)
        lines = gpd.GeoDataFrame({"edge_id":["AB","BC","AD","DC"],"status":["open"]*4,
            "confirmation":["confirmed"]*4},geometry=[LineString(pair) for pair in [(a,b),(b,c),(a,d),(d,c)]],crs=crs)
        sites = gpd.GeoDataFrame({"point_id":["base","goal"],"point_type":["rescue_base","target"]},
                                 geometry=[Point(a),Point(c)],crs=crs)
    else:
        lines = gpd.read_file(roads).to_crs(crs)
        sites = gpd.read_file(points).to_crs(crs)
        if not {"edge_id","status","confirmation"} <= set(lines) or not {"point_id","point_type"} <= set(sites):
            raise ValueError("缺少道路或救援点字段。")
        if not sites.within(boundary.geometry[0]).all():
            raise ValueError("救援点必须在本次影像范围内。")
    if sites.point_id.isna().any() or lines.edge_id.isna().any():
        raise ValueError("道路和救援点编号不能为空。")
    sites["point_id"] = sites.point_id.astype(str)
    lines["edge_id"] = lines.edge_id.astype(str)
    starts,goals = [tuple(sites.loc[sites.point_type==kind,"point_id"].astype(str))
                    for kind in ("rescue_base","target")]
    if not starts or not goals or len(starts)*len(goals)>100:
        raise ValueError("起点和目标组合须为 1–100 对。")
    lines.to_file(folder/"roads.gpkg")
    sites.to_file(folder/"points.gpkg")
    graph = build_road_graph(folder/"roads.gpkg",NetworkSpec(crs,"edge_id",
        "one_way" if "one_way" in lines else None,None,1,30,("1","True","yes"),"status"))
    template = folder/"review.csv"
    sampled = create_review_layer(asset,buildings,graph.edges_path,ReviewSpec(event,datetime.now(timezone.utc)),template)
    return dict(folder=folder,area=area,asset=asset,quality=quality,gate=gate,graph=graph,
                template=template,damage=damage,starts=starts,goals=goals,roads=sampled.road_sample_ids)


def recalculate(case, edge, state, reviewer):
    now = datetime.now(timezone.utc)
    folder = case["folder"]/uuid4().hex[:12]
    folder.mkdir()
    damage,graph,area = case["damage"],case["graph"],case["area"]
    event = damage.meta.event_id
    source = case["template"]
    with source.open(encoding="utf-8-sig",newline="") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
    path = folder/"review.csv"
    for row in rows:
        if row["object_type"]=="road" and row["object_id"]==edge:
            row.update(review_status="reviewed",road_status=state,confirmation="confirmed",
                       evidence_uri=os.path.relpath(case["asset"].path,folder),reviewed_at=now.isoformat())
    with path.open("w",encoding="utf-8-sig",newline="") as f:
        writer = csv.DictWriter(f,fieldnames=reader.fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    shutil.copyfile(source.with_suffix(".manifest.json"),path.with_suffix(".manifest.json"))
    raw = ingest_review(path,event,reviewer)
    joined = join_uav_review(source.parent/"buildings.gpkg",graph.edges_path,raw,1,folder/"qa")
    update = update_road_states(graph.edges_path,joined,now,folder/"effective.gpkg")
    if update.accepted_count != 1:
        raise ValueError("道路核查未生效，请检查证据、时间和对象编号。")
    request = DecisionRequest(event,area,graph.edges_path,source.parent/"points.gpkg",
        RouteOptions(case["starts"],case["goals"],now), PrioritySpec(area.coordinate_reference_system,100),
        damage_results=(damage,))
    summary = {"event_id":event,"synthetic":damage.meta.parameters["sample"],
               "is_substitute":case["asset"].is_substitute,"edge":edge,"state":state,"as_of":now.isoformat()}
    for name,req in [("before",request),("after",replace(request,road_network=update.effective_states_path,review_result=joined))]:
        routes = plan_routes(req)
        priority = rank_priority_areas(req,routes)
        summary[name] = {"routes":to_payload(routes),"priority":to_payload(priority)}
    dest = folder/"review_comparison.json"
    dest.write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf-8")
    return dest,summary
