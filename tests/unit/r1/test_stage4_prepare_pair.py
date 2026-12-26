"""阶段四 R1-04：prepare_pair 共同网格与联合有效掩膜测试。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
from pyproj import Transformer
from rasterio.transform import from_origin
from rasterio.warp import transform_bounds
from shapely.geometry import box

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from remote_image.core.contracts import GridSpec, RasterAsset, StudyArea  # noqa: E402
from remote_image.modules.data import interfaces, preparation  # noqa: E402

PRE = datetime(2023, 7, 24, 10, 14, tzinfo=timezone.utc)
POST = datetime(2023, 8, 5, 10, 14, tzinfo=timezone.utc)
GRID = GridSpec((10.0, 0.0, 500150.0, 0.0, -10.0, 4399850.0), 40, 40, 10.0, 10.0)


def _write_tif(path: Path, *, crs="EPSG:32650", origin=(500000.0, 4400000.0), pixel=10.0,
               width=60, height=60, value=1.0, nodata=-9999.0, block=None, count=1,
               dtype="float32", bands=None) -> None:
    transform = from_origin(origin[0], origin[1], pixel, pixel)
    profile = {"driver": "GTiff", "width": width, "height": height, "count": count, "dtype": dtype,
               "transform": transform, "nodata": nodata}
    if crs is not None:
        profile["crs"] = crs
    with rasterio.open(path, "w", **profile) as dataset:
        data = np.full((count, height, width), value, dtype=dtype)
        if block is not None:
            r0, r1, c0, c1 = block
            data[:, r0:r1, c0:c1] = nodata
        dataset.write(data)
        names = bands or tuple(f"B{i}" for i in range(1, count + 1))
        for index, name in enumerate(names[:count], start=1):
            dataset.set_band_description(index, name)


class Stage4PreparePairTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.pre_path = self.root / "pre.tif"
        self.post_path = self.root / "post.tif"
        # pre：500000..500600, 4399400..4400000；nodata 块在网格行 5..15 列 10..20
        _write_tif(self.pre_path, origin=(500000.0, 4400000.0), value=1.0, block=(20, 30, 25, 35))
        # post：500100..500700, 4399300..4399900；nodata 块在网格行 30..35 列 25..35
        _write_tif(self.post_path, origin=(500100.0, 4399900.0), value=2.0, block=(30, 40, 30, 40))
        self.area_path = self.root / "area.gpkg"
        gpd.GeoDataFrame({"name": ["area"]}, geometry=[box(500200, 4399500, 500500, 4399800)], crs="EPSG:32650").to_file(self.area_path, driver="GPKG")
        self.area = StudyArea("stage4_area", self.area_path.as_posix(), "EPSG:32650")
        self.pre = RasterAsset("pre_vv", self.pre_path, PRE, "Synthetic S1", "EPSG:32650", 10.0, ("VV",), source_type="satellite")
        self.post = RasterAsset("post_vv", self.post_path, POST, "Synthetic S1", "EPSG:32650", 10.0, ("VV",), source_type="satellite")

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_prepare_pair_writes_shared_grid_and_joint_mask(self) -> None:
        out = self.root / "prepared"

        result = interfaces.prepare_pair(self.pre, self.post, self.area, "EPSG:32650", GRID, "bilinear", out)

        self.assertEqual(result.study_area_id, "stage4_area")
        self.assertEqual(result.grid, GRID)
        self.assertEqual(result.pre_event.asset_id, "pre_vv_prepared")
        self.assertEqual(result.post_event.asset_id, "post_vv_prepared")
        self.assertEqual(result.pre_event.acquired_at, PRE)
        self.assertEqual(result.post_event.source_type, "satellite")
        for path in (result.pre_event.path, result.post_event.path, result.valid_mask, out / "preparation.json"):
            self.assertTrue(Path(path).is_file(), path)
        for path in (result.pre_event.path, result.post_event.path, result.valid_mask):
            with rasterio.open(path) as dataset:
                self.assertEqual(dataset.crs.to_string(), "EPSG:32650")
                self.assertEqual(tuple(dataset.transform)[:6], tuple(GRID.transform))
                self.assertEqual((dataset.width, dataset.height), (GRID.width, GRID.height))
        with rasterio.open(result.valid_mask) as mask_ds:
            mask = mask_ds.read(1)
        self.assertTrue(set(np.unique(mask).tolist()) <= {0, 1})
        # 研究区 30x30 像元=900；pre nodata 100（行5..15列10..20）、post nodata 100（行25..35列25..35）均在研究区内，联合有效 700
        self.assertEqual(int(mask.sum()), 700)
        self.assertEqual(int(mask[0, 0]), 0, "研究区外必须无效")
        self.assertEqual(int(mask[25, 5]), 1)
        self.assertEqual(int(mask[10, 15]), 0, "灾前 NoData 应剔除")
        self.assertEqual(int(mask[32, 30]), 0, "灾后 NoData 应剔除")
        with rasterio.open(result.post_event.path) as post_ds:
            self.assertEqual(post_ds.nodata, -9999.0)
            data = post_ds.read(1)
        self.assertTrue(np.allclose(data[mask == 1], 2.0))
        report = json.loads((out / "preparation.json").read_text(encoding="utf-8"))
        self.assertEqual(report["resampling"], "bilinear")
        self.assertEqual(report["metrics"]["valid_pixels"], 700)
        self.assertEqual(report["metrics"]["total_pixels"], 1600)
        self.assertEqual(report["metrics"]["area_pixels"], 900)
        self.assertEqual(report["input_asset_ids"], ["pre_vv", "post_vv"])

    def test_prepare_pair_reprojects_second_crs_to_target_grid(self) -> None:
        bounds_3857 = transform_bounds("EPSG:32650", "EPSG:3857", 500100, 4399300, 500700, 4399900, densify_pts=21)
        width = int((bounds_3857[2] - bounds_3857[0]) / 10.0) + 2
        height = int((bounds_3857[3] - bounds_3857[1]) / 10.0) + 2
        post_3857 = self.root / "post_3857.tif"
        _write_tif(post_3857, crs="EPSG:3857", origin=(bounds_3857[0], bounds_3857[3]), width=width, height=height,
                   value=3.0, block=None)
        post = RasterAsset("post_3857", post_3857, POST, "Synthetic reprojected", "EPSG:3857", 10.0, ("VV",), source_type="satellite")

        result = preparation.prepare_pair(self.pre, post, self.area, "EPSG:32650", GRID, "bilinear", self.root / "out3857")

        with rasterio.open(result.post_event.path) as dataset:
            self.assertEqual(dataset.crs.to_string(), "EPSG:32650")
            self.assertEqual(tuple(dataset.transform)[:6], tuple(GRID.transform))
            data = dataset.read(1)
            mask = dataset.dataset_mask() > 0
        self.assertGreater(int(mask.sum()), 0)
        self.assertTrue(np.allclose(data[mask], 3.0, atol=0.05))


class Stage4PreparePairRejectTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.area_path = self.root / "area.gpkg"
        gpd.GeoDataFrame({"name": ["area"]}, geometry=[box(500200, 4399500, 500500, 4399800)], crs="EPSG:32650").to_file(self.area_path, driver="GPKG")
        self.area = StudyArea("area", self.area_path.as_posix(), "EPSG:32650")
        self.pre_path = self.root / "pre.tif"
        self.post_path = self.root / "post.tif"
        _write_tif(self.pre_path, value=1.0)
        _write_tif(self.post_path, origin=(500100.0, 4399900.0), value=2.0)
        self.pre = RasterAsset("pre", self.pre_path, PRE, "Synthetic", "EPSG:32650", 10.0, ("B1",))
        self.post = RasterAsset("post", self.post_path, POST, "Synthetic", "EPSG:32650", 10.0, ("B1",))

    def tearDown(self) -> None:
        self._temp.cleanup()

    def _raises(self, code: str, **overrides):
        kwargs = {"pre": self.pre, "post": self.post, "area": self.area, "target_crs": "EPSG:32650", "grid": GRID}
        kwargs.update(overrides)
        with self.assertRaises(preparation.DataPreparationError) as raised:
            interfaces.prepare_pair(kwargs["pre"], kwargs["post"], kwargs["area"], kwargs["target_crs"], kwargs["grid"], "nearest", self.root / "out")
        self.assertEqual(raised.exception.code, code, str(raised.exception))
        return raised.exception

    def test_grid_without_area_overlap_is_rejected(self) -> None:
        far = GridSpec((10.0, 0.0, 600000.0, 0.0, -10.0, 4390000.0), 40, 40, 10.0, 10.0)
        self._raises("INPUT_INVALID", grid=far)

    def test_source_without_crs_is_rejected(self) -> None:
        no_crs = self.root / "no_crs.tif"
        _write_tif(no_crs, crs=None, value=1.0)
        asset = RasterAsset("no_crs", no_crs, PRE, "Synthetic", "unknown", 10.0, ("B1",))
        self._raises("CRS_MISMATCH", pre=asset)

    def test_no_common_valid_pixels_is_rejected_and_no_image_left(self) -> None:
        empty_pre = self.root / "pre_empty.tif"
        _write_tif(empty_pre, value=-9999.0)
        asset = RasterAsset("pre_empty", empty_pre, PRE, "Synthetic", "EPSG:32650", 10.0, ("B1",))
        exception = self._raises("NO_VALID_PIXELS", pre=asset)
        self.assertIn("共同有效像元", str(exception))
        self.assertFalse((self.root / "out" / "pre_event.tif").exists())
        self.assertFalse((self.root / "out" / "post_event.tif").exists())

    def test_bad_grid_geographic_target_and_missing_file_are_rejected(self) -> None:
        mismatch = GridSpec((10.0, 0.0, 500150.0, 0.0, -10.0, 4399850.0), 40, 40, 11.0, 10.0)
        self._raises("GRID_MISMATCH", grid=mismatch)
        self._raises("INPUT_INVALID", target_crs="EPSG:4326")
        missing = RasterAsset("missing", self.root / "absent.tif", PRE, "Synthetic", "EPSG:32650", 10.0, ("B1",))
        self._raises("INPUT_MISSING", pre=missing)


if __name__ == "__main__":
    unittest.main()
