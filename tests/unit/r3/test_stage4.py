import json
import subprocess
import sys
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import LineString, box

from remote_image.core.contracts import (
    DecisionResult, OrthomosaicRequest, RasterAsset, ResultMeta, ReviewResult, RouteOptions, StudyArea,
)
from remote_image.core.validation import validate_contract
from remote_image.modules.decision.interfaces import update_road_states
from remote_image.modules.decision.stage4 import compare_decisions
from remote_image.modules.uav.interfaces import build_orthomosaic, check_orthomosaic
from remote_image.modules.uav.stage4 import measure_aoi_coverage
from scripts.r3_stage4_road_case import run


def test_effective_area_and_command(monkeypatch):
    with TemporaryDirectory() as temp:
        root = Path(temp)
        crs = "EPSG:32650"
        path = root/"test.tif"
        with rasterio.open(path, "w", driver="GTiff", width=2, height=2, count=1,
                           crs=crs, transform=from_origin(0,2,1,1), dtype="uint8", nodata=0) as dst:
            dst.write(np.array([[1,0],[1,1]], dtype="uint8"), 1)
        area = StudyArea("test", box(.5,0,2.5,2).wkt, crs)
        asset = RasterAsset("fixture", path, None, "synthetic", crs)
        report = measure_aoi_coverage(asset, area, crs)
        validate_contract(report)
        assert report.status == "warning" and report.metrics["valid_ratio"] == .5
        assert measure_aoi_coverage(asset, area, crs, .5).status == "pass"
        assert measure_aoi_coverage(asset, replace(area, boundary=box(3,3,4,4).wkt), crs).status == "fail"
        with pytest.raises(ValueError):
            measure_aoi_coverage(asset, area, "EPSG:4326")
        raw = root/"raw"
        raw.mkdir()
        for i in range(3):
            (raw/f"{i}.jpg").touch()
        req = OrthomosaicRequest("sim", area, raw, "unknown", "none", None, root/"out")
        fake = root/"stub.py"
        fake.write_text("import sys,shutil,pathlib\np=pathlib.Path(sys.argv[-2])/sys.argv[-1]/'odm_orthophoto'\n"
                        "p.mkdir()\nshutil.copy(sys.argv[1],p/'odm_orthophoto.tif')\nprint('stub')", encoding="utf8")
        monkeypatch.setenv("REMOTE_IMAGE_ODM_COMMAND", json.dumps([sys.executable,str(fake),str(path)]))
        result = build_orthomosaic(req)
        assert check_orthomosaic(result,None,crs,.8).status == "fail"
        record = next(req.output_dir.glob("*/build.json"))
        assert json.loads(record.read_text(encoding="utf8"))["photo_count"] == 3
        assert "stub" in record.with_name("odm.log").read_text()
        monkeypatch.setenv("REMOTE_IMAGE_ODM_COMMAND", json.dumps([sys.executable,"-c","exit(2)"]))
        with pytest.raises(subprocess.CalledProcessError):
            build_orthomosaic(req)
        assert {json.loads(p.read_text(encoding="utf8"))["status"]
                for p in req.output_dir.glob("*/build.json")} == {"success","failed"}


def test_t04_and_grid_boundary():
    with TemporaryDirectory() as temp:
        root = Path(temp)/"t04"
        a,b,c,d = (-10,0),(0,0),(30,0),(15,0)
        roads = gpd.GeoDataFrame(dict(id=["AB","BC","BD","DC"]),
            geometry=[LineString([a,b]),LineString([b,c]),LineString([b,(7.5,10),d]),
                      LineString([d,c])], crs=32650)
        outcomes = run(roads,root,direct_id="BC:0",start=a)
        result = outcomes["detour"]
        assert (result.before.mean_distance_m,result.after.mean_distance_m) == (40,50)
        assert result.after.mean_detour_ratio == 1.25
        assert outcomes["isolated"].newly_unreachable_goal_ids == ("goal",)
        assert outcomes["isolated"].before.mean_distance_m is None

        def read(name):
            artifacts = json.loads((root/name/"decision_result.json").read_text())["artifacts"]
            return DecisionResult({k:Path(v) for k,v in artifacts.items()}, ResultMeta("2.0","sim-closure","cycle",(),"sim","1"))

        before, after = read("before"), read("isolated")
        for decision, score in [(before,0),(after,1)]:
            grid = gpd.read_file(decision.artifacts["priority_areas"])
            assert grid.score.dropna().tolist() == [score]
        opts = RouteOptions(("base",),("goal",),datetime(2026,12,31,tzinfo=timezone.utc))
        mismatch = compare_decisions(before,after,opts,replace(opts,unknown_policy="penalize"))
        assert not mismatch.inputs_and_parameters_match and not mismatch.newly_unreachable_goal_ids
        bad = replace(after,artifacts={**after.artifacts,"routes":before.artifacts["routes"]})
        assert compare_decisions(before,bad,opts,opts).after.confirmed_blocked_crossings == 2
        path = before.artifacts["road_network"]
        with pytest.raises(ValueError,match="overwrite"):
            update_road_states(path,None,opts.as_of,path)

        # T03: one current confirmation, pending, expired and missing evidence.
        records = gpd.read_file(path)[["edge_id", "geometry"]].copy()
        records = records.assign(event_id="sim-closure", road_status="blocked", confirmation="confirmed",
            reviewer_id="sim", reviewed_at=opts.as_of.isoformat(), evidence_uri="simulation:t03",
            review_status="reviewed")
        records.loc[1, "review_status"] = "pending"
        records.loc[2, "expires_at"] = opts.as_of.isoformat()
        records.loc[3, "evidence_uri"] = ""
        records.to_file(root/"t03.gpkg")
        review = ReviewResult({"road_state_updates": root/"t03.gpkg"}, before.meta)
        update = update_road_states(path, review, opts.as_of, root/"t03_effective.gpkg")
        assert (update.accepted_count, update.rejected_count) == (1,3)
        assert gpd.read_file(path).status.eq("open").all()
