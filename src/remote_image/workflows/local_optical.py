"""CPU inference for paired satellite chips. Unreferenced inputs stay local."""
import json
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import numpy as np
import rasterio
from rasterio.features import shapes
from rasterio.transform import from_origin
from shapely.geometry import shape, box
from PIL import Image, ImageDraw

from remote_image.core.contracts import DamageRequest, InferenceOptions, RasterAsset, StudyArea
from remote_image.core.damage_validation import validate_damage_output
from remote_image.core.model_manifest import load_model_manifest
from remote_image.core.serialization import to_payload

LOCAL = 'LOCAL_CS["Image coordinates",UNIT["metre",1],AXIS["Easting",EAST],AXIS["Northing",NORTH]]'


def prepare(path, dest, resolution):
    if path.suffix.lower() in (".png", ".jpg", ".jpeg"):
        if not .1 <= resolution <= 1:
            raise ValueError("分辨率必须在 0.1 至 1 米/像素之间。")
        with Image.open(path) as im:
            if im.format not in ("PNG", "JPEG") or im.mode != "RGB":
                raise ValueError("请使用三通道 RGB 的 PNG 或 JPEG。")
            check_size(*im.size)
            rgb = np.asarray(im).transpose(2, 0, 1)
        with rasterio.open(dest, "w", driver="GTiff", width=rgb.shape[2], height=rgb.shape[1],
                           count=3, dtype="uint8", crs=LOCAL,
                           transform=from_origin(0, rgb.shape[1]*resolution, resolution, resolution)) as dst:
            dst.write(rgb)
        return dest
    with rasterio.open(path, driver="GTiff") as src:
        check_size(src.width, src.height)
        if not src.crs or src.count != 3 or set(src.dtypes) != {"uint8"}:
            raise ValueError("GeoTIFF 需带坐标系且为 8 位三通道 RGB。")
        if src.transform.b or src.transform.d or src.transform.a <= 0 or src.transform.e >= 0:
            raise ValueError("请先重投影为北向上的规则网格。")
        if not src.dataset_mask().all():
            raise ValueError("请裁切至两期均有有效像元的区域。")
    return path


def check_size(w, h):
    if min(w, h) < 32 or max(w, h) > 4096:
        raise ValueError("本地测试支持每边 32 至 4096 像素，请先裁切。")


def locate(adapter, pre, post, transform):
    import torch
    norm = adapter.manifest.input_spec.normalization
    mean, std = [np.array([norm[k+"_"+c] for c in "rgb"], dtype=np.float32)[:, None, None]
                 for k in ("mean", "std")]
    _, h, w = pre.shape
    prob = np.zeros((h,w), np.float32)
    counts = np.zeros_like(prob)
    def starts(n):
        return sorted(set(range(0, max(n-512, 1), 384)) | {max(n-512, 0)})
    with torch.inference_mode():
        for y in starts(h):
            for x in starts(w):
                sl = np.s_[y:y+512, x:x+512]
                a,b = prob[sl].shape
                def tensor(image):
                    chip = image[:, y:y+a, x:x+b].astype(np.float32)
                    chip = (chip*norm["input_scale"]-mean)/std
                    return torch.from_numpy(np.pad(chip, ((0,0),(0,-a%32),(0,-b%32)), mode="edge"))[None]
                out = adapter.bundle.localizer(tensor(pre), tensor(post))
                prob[sl] += out["building_logits"][0,0,:a,:b].sigmoid().numpy()
                counts[sl] += 1
    mask = (prob/counts >= .5).astype("uint8")
    polygons = []
    for geometry, _ in shapes(mask, mask=mask.astype(bool), transform=transform):
        geom = shape(geometry)
        if geom.area >= abs(transform.a*transform.e)*9:
            polygons.append(geom)
            if len(polygons) > 1000:
                raise ValueError("候选超过 1000 个，请先裁切影像。")
    return polygons


def flood_context(manifest_path, buildings, event):
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if data.get("synthetic") or data["event_id"] != event:
        raise ValueError("仅可关联同一事件的历史洪水结果。")
    layer = next(item for item in data["layers"] if item["layer_id"] == "flood_mask")
    mask = (manifest_path.parent/layer["path"]).resolve()
    if layer["event_id"] != event or not mask.is_relative_to(manifest_path.parent.resolve()):
        raise ValueError("洪水图层事件或路径不匹配。")
    with rasterio.open(mask) as src:
        points = buildings.to_crs(src.crs).representative_point()
        values = [int(v[0]) if not np.ma.is_masked(v[0]) else 255
                  for v in src.sample([(p.x,p.y) for p in points],indexes=[1],masked=True)]
    if not any(v in (0,1) for v in values):
        raise ValueError("建筑与所选事件的有效洪水范围无交集，请取消关联或更换影像。")
    return {str(k):{0:"非候选",1:"水体候选"}.get(v,"未知") for k,v in zip(buildings.building_id,values)}


def run_pair(root, pre, post, resolution=.5, footprints=None, sample=False, flood=None, output_root=None):
    import geopandas as gpd
    from remote_image.modules.damage.final_adapter import HierarchicalDamageAdapter
    from pyproj import Geod
    folder = (output_root or root/"outputs"/"local")/uuid4().hex[:16]
    folder.mkdir(parents=True)
    local = pre.suffix.lower() not in (".tif", ".tiff")
    if local != (post.suffix.lower() not in (".tif", ".tiff")):
        raise ValueError("不能混用有定位和无定位的影像。")
    if local and footprints:
        raise ValueError("无定位影像只能使用像素空间自动定位。")
    paths = [prepare(p, folder/f"{i}.tif", resolution) for i,p in enumerate((pre, post))]
    with rasterio.open(paths[0]) as first, rasterio.open(paths[1]) as second:
        if first.shape != second.shape or first.crs != second.crs or not first.transform.almost_equals(second.transform):
            raise ValueError("灾前、灾后影像必须同尺寸、同投影、同像元网格。")
        tr, crs = first.transform, first.crs
        bounds = box(*first.bounds)
        if crs.is_geographic:
            x,y = bounds.centroid.coords[0]
            sizes = [Geod(ellps="WGS84").inv(x,y,*p)[2] for p in [(x+tr.a,y),(x,y+tr.e)]]
        else:
            factor = 1 if local else crs.linear_units_factor[1]
            sizes = [tr.a*factor, -tr.e*factor]
        if not all(.1 <= v <= 1 for v in sizes):
            raise ValueError("模型要求两轴分辨率均为 0.1 至 1 米/像素。")
        images = first.read(), second.read()
    manifest = load_model_manifest(root/"models/manifests/damage-two-stage-hierarchical-r50-v2.json", project_root=root)
    model = HierarchicalDamageAdapter.from_manifest(manifest, device="cpu", output_root=folder)
    if footprints:
        buildings = gpd.read_file(footprints).to_crs(crs)
        if buildings.empty or len(buildings)>1000 or not buildings.geom_type.isin(["Polygon","MultiPolygon"]).all() or not buildings.is_valid.all() or not buildings.covered_by(bounds).all():
            raise ValueError("需提供 1–1000 个完全位于影像内的有效建筑面。")
        if "building_id" in buildings and buildings.building_id.isna().any():
            raise ValueError("建筑编号缺失。")
    else:
        polygons = locate(model, *images, tr)
        if not polygons:
            return folder, None
        buildings = gpd.GeoDataFrame(geometry=polygons, crs=crs)
    if "building_id" not in buildings:
        buildings["building_id"] = [f"B{i+1}" for i in range(len(buildings))]
    event = "local-"+folder.name
    context = {}
    if flood:
        if local or sample:
            raise ValueError("无定位或合成影像不能关联历史洪水。")
        event = json.loads(flood.read_text(encoding="utf-8"))["event_id"]
        context = flood_context(flood,buildings,event)
    bp = folder/"buildings.gpkg"
    buildings[["building_id","geometry"]].to_file(bp)
    area = StudyArea("chip", bounds.wkt, crs.to_string())
    assets = [RasterAsset(k,p,None,"satellite",crs.to_string(),max(sizes),("R","G","B"),
                          source_type="satellite", is_substitute=sample or local)
              for k,p in zip(("pre","post"),paths)]
    req = DamageRequest(event_id=event, study_area=area, pre_event=assets[0],
                        post_event=assets[1], building_footprints=bp, model_name=manifest.model_name,
                        model_version=manifest.model_version, task=manifest.task)
    result = model.predict(req,InferenceOptions(device="cpu",batch_size=2,confidence_threshold=.3))
    note = ("合成验收样例" if sample else "本地影像测试") + ("，仅像素坐标，禁止地理叠加" if local else "")
    meta = replace(result.meta, warnings=(note,), parameters={**result.meta.parameters,
        "geometry_source":"provided" if footprints else "localizer_sigmoid_0.5_min9px",
        "flood_manifest":str(flood) if flood else None, "pixel_only":local, "sample":sample,"resolution_m":sizes})
    result = replace(result,meta=meta)
    result.artifacts["metadata"].write_text(json.dumps(to_payload(meta),ensure_ascii=False,indent=2),encoding="utf-8")
    report = validate_damage_output(req,manifest,result)
    if not report.valid:
        raise ValueError(str(report.errors))
    out = result.artifacts["metadata"].parent
    if not local and not sample and all(p.resolve().is_relative_to((root/"outputs").resolve()) for p in paths):
        (folder/"inputs.json").write_text(json.dumps({k:str(p.resolve().relative_to(root.resolve()))
            for k,p in zip(("pre","post"),paths)}),encoding="utf-8")
    if context:
        (out/"flood_context.json").write_text(json.dumps(context,ensure_ascii=False),encoding="utf-8")
    (out/"damage_result.json").write_text(json.dumps(to_payload(result),ensure_ascii=False,indent=2),encoding="utf-8")
    return out, result


def overlay(post, frame, palette, resolution):
    if post.suffix.lower() in (".png",".jpg",".jpeg"):
        with Image.open(post) as im:
            img = im.convert("RGB")
        inv = ~from_origin(0, img.height*resolution, resolution, resolution)
    else:
        with rasterio.open(post) as src:
            img = Image.fromarray(src.read().transpose(1,2,0))
            inv = ~src.transform
    draw = ImageDraw.Draw(img)
    for row in frame.itertuples():
        geom = row.geometry
        for poly in getattr(geom,"geoms",[geom]):
            draw.line([inv*xy[:2] for xy in poly.exterior.coords], fill=palette[row.damage_class][1], width=2)
    return img
