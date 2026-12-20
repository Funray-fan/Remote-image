"""Local acceptance. Real CPU check runs when the released weights are installed."""
import json
from pathlib import Path

import geopandas as gpd
import numpy as np
from PIL import Image
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from remote_image.workflows.local_optical import flood_context, prepare, run_pair

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT/"tests/fixtures/c2_acceptance"
WEIGHT = ROOT/"models/damage-two-stage-hierarchical-r50/v1/model.pt"


def test_flood_points_and_wrong_event(tmp_path):
    with rasterio.open(tmp_path/"mask.tif","w",driver="GTiff",width=3,height=1,count=1,
                       dtype="uint8",crs="EPSG:32650",transform=from_origin(0,1,1,1),nodata=255) as dst:
        dst.write(np.array([[[1,0,255]]],dtype=np.uint8))
    manifest = tmp_path/"layers.json"
    manifest.write_text(json.dumps({"event_id":"a","layers":[{"event_id":"a","layer_id":"flood_mask","path":"mask.tif"}]}))
    buildings = gpd.GeoDataFrame({"building_id":["A","B","C"]}, geometry=[box(i,0,i+1,1) for i in range(3)],crs=32650)
    assert flood_context(manifest,buildings,"a")=={"A":"水体候选","B":"非候选","C":"未知"}
    with pytest.raises(ValueError):
        flood_context(manifest,buildings,"b")
    with pytest.raises(ValueError):
        flood_context(manifest,buildings.iloc[2:],"a")


@pytest.mark.parametrize("suffix",["jpg","png"])
def test_pixel_coordinates_only(tmp_path,suffix):
    path = tmp_path/f"chip.{suffix}"
    Image.new("RGB",(80,65)).save(path)
    with rasterio.open(prepare(path,tmp_path/"chip.tif",.5)) as src:
        assert src.crs.to_epsg() is None and src.res == (.5,.5)
        assert src.shape == (65,80)


@pytest.mark.skipif(not WEIGHT.is_file(),reason="Release weights are stored outside Git")
def test_live_c2_to_review(tmp_path):
    from remote_image.workflows.local_review import prepare_review,recalculate
    pre,post = FIXTURE/"pre_event.tif",FIXTURE/"post_event.tif"
    # Keep the model package at its real path, isolate all generated artifacts.
    out,damage = run_pair(ROOT,pre,post,footprints=FIXTURE/"buildings.geojson",sample=True,output_root=tmp_path)
    actual = gpd.read_file(damage.artifacts["damage_vector"]).set_index("building_id")
    expected = json.loads((FIXTURE/"expected_output.json").read_text(encoding="utf-8"))
    assert len(actual)==expected["building_count"]
    for row in expected["expected_buildings"]:
        pred = actual.loc[row["building_id"]]
        assert pred.damage_class == row["damage_class"]
        assert abs(pred.confidence-row["confidence"]) < row["confidence_tolerance"]
    case = prepare_review(ROOT,damage,post)
    assert case["asset"].is_substitute
    _,report = recalculate(case,"BC:0","blocked","acceptance")
    before,after = [gpd.read_file(report[k]["routes"]["routes_path"]).iloc[0] for k in ("before","after")]
    assert before.length_m==40 and after.length_m==50 and "BC:0" not in after.edge_ids
    assert report["after"]["priority"]["area_count"]>0
