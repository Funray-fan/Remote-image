"""阶段四 R1-05：prepare_model_inputs 按 ModelInputSpec 校验并准备光学输入。"""

from __future__ import annotations

import json
import math
import sys
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from remote_image.core.contracts import ModelInputSpec, RasterAsset, StudyArea  # noqa: E402
from remote_image.modules.data import interfaces, model_inputs  # noqa: E402

PRE = datetime(2023, 7, 24, 10, 14, tzinfo=timezone.utc)
POST = datetime(2023, 8, 5, 10, 14, tzinfo=timezone.utc)


def _write_rgb(path: Path, *, values=(10, 20, 30), nodata=0, block=None, dtype="uint8",
               pixel=0.5, width=80, height=60, origin=(500000.0, 4400000.0), crs="EPSG:32650") -> None:
    transform = from_origin(origin[0], origin[1], pixel, pixel)
    profile = {"driver": "GTiff", "width": width, "height": height, "count": 3, "dtype": dtype,
               "transform": transform, "nodata": nodata}
    if crs:
        profile["crs"] = crs
    with rasterio.open(path, "w", **profile) as dataset:
        data = np.zeros((3, height, width), dtype=dtype)
        for index, value in enumerate(values):
            data[index, :, :] = value
        if block is not None:
            r0, r1, c0, c1 = block
            data[:, r0:r1, c0:c1] = nodata
        dataset.write(data)
        for index, name in enumerate(("B", "G", "R"), start=1):
            dataset.set_band_description(index, name)


class Stage4ModelInputsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.pre_path = self.root / "pre_optical.tif"
        self.post_path = self.root / "post_optical.tif"
        _write_rgb(self.pre_path, values=(1, 2, 3), nodata=255, block=(20, 25, 10, 15))
        _write_rgb(self.post_path, values=(10, 20, 30), nodata=0)
        self.area_path = self.root / "area.gpkg"
        gpd.GeoDataFrame({"name": ["area"]}, geometry=[box(500005, 4399975, 500035, 4399990)], crs="EPSG:32650").to_file(self.area_path, driver="GPKG")
        self.area = StudyArea("opt_area", self.area_path.as_posix(), "EPSG:32650")
        self.spec = ModelInputSpec(
            sensors=("satellite",), bands=("R", "G", "B"),
            pixel_size_min_m=0.1, pixel_size_max_m=1.0, requires_pre_event=True,
            normalization={"input_scale": 1 / 255, "mean_r": 0.485, "std_r": 0.229},
            tile_size_px=16, nodata_policy="mask_invalid_pixels",
        )
        self.pre = RasterAsset("pre_opt", self.pre_path, PRE, "Synthetic optical", "EPSG:32650", 0.5,
                               ("B", "G", "R"), source_type="satellite", is_substitute=True)
        self.post = RasterAsset("post_opt", self.post_path, POST, "Synthetic optical", "EPSG:32650", 0.5,
                                ("B", "G", "R"), source_type="satellite", is_substitute=True)

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_model_inputs_reorder_bands_resample_and_record_spec(self) -> None:
        out = self.root / "model_in"

        result = interfaces.prepare_model_inputs(self.pre, self.post, self.area, self.spec, out)

        self.assertEqual(result.study_area_id, "opt_area")
        self.assertAlmostEqual(result.grid.pixel_size_x_m, 0.5, places=9)
        self.assertAlmostEqual(result.grid.pixel_size_y_m, 0.5, places=9)
        self.assertEqual((result.grid.width, result.grid.height), (60, 30))
        self.assertEqual(result.pre_event.bands, ("R", "G", "B"))
        self.assertEqual(result.post_event.bands, ("R", "G", "B"))
        self.assertEqual(result.post_event.source_type, "satellite")
        self.assertTrue(result.post_event.is_substitute)
        self.assertEqual(result.post_event.acquired_at, POST)
        self.assertEqual(result.pre_event.acquired_at, PRE)
        for path in (result.pre_event.path, result.post_event.path, result.valid_mask,
                     out / "tile_windows.json", out / "preparation.json"):
            self.assertTrue(Path(path).is_file(), path)
        with rasterio.open(result.post_event.path) as dataset:
            self.assertEqual(dataset.crs.to_string(), "EPSG:32650")
            self.assertEqual(dataset.count, 3)
            self.assertEqual(dataset.descriptions, ("R", "G", "B"), "输出波段必须按 spec.bands 顺序重排")
            post_data = dataset.read()
        with rasterio.open(result.pre_event.path) as dataset:
            self.assertEqual(dataset.descriptions, ("R", "G", "B"))
            self.assertEqual(dataset.dtypes[0], "uint8")
            pre_data = dataset.read()
        # 源文件波段顺序 B,G,R；spec 要 R,G,B → 输出第 1 带应等于源 R(30)，第 3 带等于源 B(10)
        self.assertTrue(np.all(post_data[0] == 30))
        self.assertTrue(np.all(post_data[1] == 20))
        self.assertTrue(np.all(post_data[2] == 10))
        with rasterio.open(result.valid_mask) as dataset:
            mask = dataset.read(1)
        self.assertTrue(set(np.unique(mask).tolist()) <= {0, 1})
        self.assertEqual(int(mask.sum()), 1775, "研究区 60x30=1800 像元，灾前 nodata 5x5=25 应剔除")
        self.assertTrue(np.all(post_data[:, mask == 1][0] == 30))

        tiles = json.loads((out / "tile_windows.json").read_text(encoding="utf-8"))["tiles"]
        self.assertEqual(len(tiles), math.ceil(60 / 16) * math.ceil(30 / 16))
        self.assertTrue(all(tile["width"] <= 16 and tile["height"] <= 16 for tile in tiles))
        self.assertEqual(tiles[0]["tile_id"], "r000000_c000000")
        metadata = json.loads((out / "preparation.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["bands"], ["R", "G", "B"])
        self.assertEqual(metadata["sensors"], ["satellite"])
        self.assertEqual(metadata["normalization"], self.spec.normalization)
        self.assertFalse(metadata["normalization_applied"])
        self.assertEqual(metadata["tile_size_px"], 16)
        self.assertEqual(metadata["nodata_policy"], "mask_invalid_pixels")
        self.assertEqual(metadata["valid_pixel_count"], 1775)
        self.assertEqual(metadata["input_asset_ids"], ["pre_opt", "post_opt"])

    def test_model_inputs_refuse_when_spec_not_met(self) -> None:
        out = self.root / "rejected"

        cases = [
            ("INPUT_MISSING", {"pre": None}),
            ("INPUT_INVALID", {"pre": replace(self.pre, source_type="uav_orthomosaic")}),
            ("INPUT_INVALID", {"spec": replace(self.spec, bands=("R", "G", "B", "NIR"))}),
            ("INPUT_INVALID", {"spec": replace(self.spec, pixel_size_min_m=2.0, pixel_size_max_m=5.0)}),
            ("INPUT_INVALID", {"spec": replace(self.spec, tile_size_px=0)}),
            ("INPUT_INVALID", {"spec": replace(self.spec, normalization={"mean": float("nan")})}),
            ("INPUT_INVALID", {"pre": replace(self.pre, acquired_at=POST + timedelta(days=1))}),
        ]
        for code, override in cases:
            kwargs = {"pre": self.pre, "post": self.post, "area": self.area, "spec": self.spec}
            kwargs.update(override)
            with self.subTest(code=code, override=list(override)):
                with self.assertRaises(model_inputs.ModelInputError) as raised:
                    interfaces.prepare_model_inputs(kwargs["pre"], kwargs["post"], kwargs["area"], kwargs["spec"], out)
                self.assertEqual(raised.exception.code, code, str(raised.exception))
                self.assertFalse((out / "post_event.tif").exists())

    def test_area_outside_or_missing_crs_is_rejected(self) -> None:
        far = self.root / "far.gpkg"
        gpd.GeoDataFrame({"name": ["far"]}, geometry=[box(600000, 4300000, 600100, 4300100)], crs="EPSG:32650").to_file(far, driver="GPKG")
        far_area = StudyArea("far", far.as_posix(), "EPSG:32650")
        with self.assertRaises(model_inputs.ModelInputError) as raised:
            interfaces.prepare_model_inputs(self.pre, self.post, far_area, self.spec, self.root / "out_far")
        self.assertEqual(raised.exception.code, "INPUT_INVALID")

        no_crs = self.root / "post_no_crs.tif"
        _write_rgb(no_crs, values=(10, 20, 30), nodata=0, crs=None)
        post = replace(self.post, path=no_crs)
        with self.assertRaises(model_inputs.ModelInputError) as missing:
            interfaces.prepare_model_inputs(self.pre, post, self.area, self.spec, self.root / "out_nocrs")
        self.assertEqual(missing.exception.code, "CRS_MISMATCH")


if __name__ == "__main__":
    unittest.main()
