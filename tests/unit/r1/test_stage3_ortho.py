"""阶段三 R1：正射登记、按研究区裁切与交接件测试。"""

from __future__ import annotations

import dataclasses
import json
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import rasterio

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from remote_image.core.contracts import AssetRecord  # noqa: E402
from remote_image.core.validation import validate_payload  # noqa: E402
from remote_image.modules.data import ortho  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "stage3_synthetic"
ORTHO = FIXTURES / "ortho_source.tif"
AREA = FIXTURES / "study_area.geojson"
AREA_OUTSIDE = FIXTURES / "study_area_outside.geojson"
NO_CRS = FIXTURES / "ortho_no_crs.tif"
ACQUIRED = datetime(2026, 11, 20, 2, 30, tzinfo=timezone.utc)


class Stage3OrthoTests(unittest.TestCase):
    def setUp(self) -> None:
        """全部操作在临时目录的副本上做，确保仓库样例只读。"""
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.source = self.root / "ortho_source.tif"
        shutil.copyfile(ORTHO, self.source)
        self.asset = ortho.raster_asset_from_file(
            self.source,
            "stage3_synthetic_ortho_source",
            "Synthetic ortho fixture",
            acquired_at=ACQUIRED,
            source_type="uav_orthomosaic",
            is_substitute=True,
            quality_notes="synthetic fixture: 仅验证流程，不代表真实灾区精度",
        )
        self.area = ortho.study_area_from_file(AREA, identifier="stage3_synthetic_area")

    def tearDown(self) -> None:
        self._temp.cleanup()

    def _record(self, asset, status="acquired", sha256=None, coverage=""):
        return AssetRecord(
            asset_id=asset.asset_id,
            source_url=None,
            retrieved_at=None,
            license_id="synthetic-fixture",
            sha256=sha256,
            spatial_coverage=coverage,
            time_range=(ACQUIRED, ACQUIRED),
            status=status,
        )

    # ------------------------------------------------------------ 登记台账

    def test_register_asset_fills_hash_and_is_idempotent(self) -> None:
        catalog = self.root / "assets.json"
        stored = ortho.register_asset(self.asset, self._record(self.asset), catalog)

        self.assertEqual(stored.sha256, ortho.sha256_file(self.source))
        self.assertTrue(stored.spatial_coverage.endswith("ortho_source.tif"))

        payload = json.loads(catalog.read_text(encoding="utf-8"))
        self.assertEqual(payload["schema_version"], "2.0")
        self.assertEqual(len(payload["assets"]), 1)
        entry = payload["assets"][0]
        validate_payload("RasterAsset", entry["asset"])
        validate_payload("AssetRecord", entry["record"])
        self.assertEqual(entry["asset"]["source_type"], "uav_orthomosaic")
        self.assertTrue(entry["asset"]["is_substitute"])

        # 重跑只更新同一条目，不产生重复资产。
        ortho.register_asset(self.asset, self._record(self.asset, status="verified"), catalog)
        payload = json.loads(catalog.read_text(encoding="utf-8"))
        self.assertEqual(len(payload["assets"]), 1)
        self.assertEqual(payload["assets"][0]["record"]["status"], "verified")

    def test_update_asset_status_is_forward_only(self) -> None:
        catalog = self.root / "assets.json"
        ortho.register_asset(self.asset, self._record(self.asset), catalog)

        updated = ortho.update_asset_status(catalog, self.asset.asset_id, "usable", note="空间检查通过")
        self.assertEqual(updated.status, "usable")
        self.assertIn("空间检查通过", updated.limitations)
        validate_payload("AssetRecord", json.loads(catalog.read_text(encoding="utf-8"))["assets"][0]["record"])

        with self.assertRaises(ortho.OrthoRegistrationError) as raised:
            ortho.update_asset_status(catalog, self.asset.asset_id, "planned")
        self.assertEqual(raised.exception.code, "INPUT_INVALID")

        with self.assertRaises(ortho.OrthoRegistrationError) as missing:
            ortho.update_asset_status(catalog, "not_registered", "usable")
        self.assertEqual(missing.exception.code, "INPUT_MISSING")

    def test_asset_id_mismatch_is_rejected(self) -> None:
        bad = self._record(self.asset)
        bad = AssetRecord(
            asset_id="other_id", source_url=bad.source_url, retrieved_at=bad.retrieved_at,
            license_id=bad.license_id, sha256=None, spatial_coverage="",
            time_range=bad.time_range, status="acquired",
        )
        with self.assertRaises(ortho.OrthoRegistrationError) as raised:
            ortho.register_asset(self.asset, bad, self.root / "assets.json")
        self.assertEqual(raised.exception.code, "INPUT_INVALID")

    # ------------------------------------------------------------ 裁切

    def test_clip_to_area_keeps_flags_and_input_untouched(self) -> None:
        before = ortho.sha256_file(self.source)
        output = self.root / "ortho.tif"
        clipped = ortho.clip_to_area(self.asset, self.area, "EPSG:32650", output, "nearest")

        self.assertEqual(clipped.asset_id, f"{self.asset.asset_id}_clip")
        self.assertEqual(clipped.source_type, "uav_orthomosaic")
        self.assertTrue(clipped.is_substitute)
        self.assertEqual(clipped.acquired_at, ACQUIRED)
        self.assertEqual(clipped.coordinate_reference_system, "EPSG:32650")
        self.assertAlmostEqual(clipped.pixel_size_m, 0.1, places=6)
        self.assertEqual(ortho.sha256_file(self.source), before, "裁切不得改写输入正射")

        area_bounds = self.area_geometry_bounds()
        with rasterio.open(clipped.path) as dataset:
            self.assertEqual(dataset.crs.to_string(), "EPSG:32650")
            self.assertEqual(dataset.count, len(self.asset.bands))
            bounds = dataset.bounds
            mask = dataset.dataset_mask()
        self.assertGreaterEqual(bounds.left, area_bounds[0] - 0.15)
        self.assertGreaterEqual(bounds.bottom, area_bounds[1] - 0.15)
        self.assertLessEqual(bounds.right, area_bounds[2] + 0.15)
        self.assertLessEqual(bounds.top, area_bounds[3] + 0.15)
        self.assertGreater(int(mask.sum()), 0)
        self.assertTrue(clipped.footprint and clipped.footprint.is_file())
        extent = clipped.path.with_name(f"{clipped.path.stem}_valid_extent.geojson")
        self.assertTrue(extent.is_file())

        footprint_payload = json.loads(clipped.footprint.read_text(encoding="utf-8"))
        self.assertEqual(footprint_payload["type"], "FeatureCollection")
        lon, lat = footprint_payload["features"][0]["geometry"]["coordinates"][0][0]
        self.assertTrue(110 < lon < 125, "GeoJSON 必须写 EPSG:4326 经纬度")
        self.assertTrue(35 < lat < 45)

        report = ortho.validate_clipped_ortho(
            self.asset, clipped, self.area, "EPSG:32650",
            source_sha256=before,
        )
        self.assertNotEqual(report.status, "fail")
        self.assertFalse([check for check in report.checks if check.status == "fail"])
        self.assertEqual(report.metrics["sha256"], ortho.sha256_file(clipped.path))
        self.assertGreater(report.metrics["valid_fraction"], 0.5)
        # 样例在裁切范围内留了一条 NoData 带，有效范围必须真的出现缺口。
        self.assertLess(report.metrics["valid_fraction"], 0.95)
        validate_payload("RasterValidationReport", ortho.to_payload(report))

    def test_clip_to_area_reprojects_from_wgs84_area(self) -> None:
        """研究区为 4326、正射为 32650 时应落到目标投影网格，而不是写经纬度栅格。"""
        clipped = ortho.clip_to_area(
            self.asset, self.area, "EPSG:3857", self.root / "webmerc.tif", "bilinear",
        )
        with rasterio.open(clipped.path) as dataset:
            self.assertEqual(dataset.crs.to_string(), "EPSG:3857")
            pixel = abs(dataset.transform.a)
        self.assertGreater(pixel, 0)
        self.assertAlmostEqual(clipped.pixel_size_m, pixel, places=9)

    def area_geometry_bounds(self):
        import geopandas as gpd
        from pyproj import Transformer

        frame = gpd.read_file(AREA)
        transformer = Transformer.from_crs(frame.crs, "EPSG:32650", always_xy=True)
        return ortho._reproject_geometry(frame.geometry.union_all(), transformer).bounds

    def test_clip_rejects_overwrite_geographic_target_and_outside_area(self) -> None:
        with self.assertRaises(ortho.OrthoRegistrationError) as overwrite:
            ortho.clip_to_area(self.asset, self.area, "EPSG:32650", self.source, "nearest")
        self.assertEqual(overwrite.exception.code, "INPUT_INVALID")

        with self.assertRaises(ortho.OrthoRegistrationError) as geographic:
            ortho.clip_to_area(self.asset, self.area, "EPSG:4326", self.root / "wgs.tif", "nearest")
        self.assertEqual(geographic.exception.code, "INPUT_INVALID")
        self.assertIn("投影", str(geographic.exception))

        outside = ortho.study_area_from_file(AREA_OUTSIDE, identifier="outside")
        with self.assertRaises(ortho.OrthoRegistrationError) as no_overlap:
            ortho.clip_to_area(self.asset, outside, "EPSG:32650", self.root / "outside.tif", "nearest")
        self.assertEqual(no_overlap.exception.code, "INPUT_INVALID")
        self.assertIn("没有重叠", str(no_overlap.exception))

    def test_clip_requires_readable_georeferenced_source(self) -> None:
        missing = ortho.raster_asset_from_file(
            ORTHO, "missing_source", "Synthetic ortho fixture",
        )
        missing = dataclasses.replace(missing, path=self.root / "absent.tif")
        with self.assertRaises(ortho.OrthoRegistrationError) as absent:
            ortho.clip_to_area(missing, self.area, "EPSG:32650", self.root / "out.tif", "nearest")
        self.assertEqual(absent.exception.code, "INPUT_MISSING")

        with self.assertRaises(ortho.OrthoRegistrationError) as no_crs:
            ortho.raster_asset_from_file(NO_CRS, "no_crs", "fixture")
        self.assertEqual(no_crs.exception.code, "CRS_MISMATCH")

    # ------------------------------------------------------------ 端到端交接

    def test_register_stage3_ortho_writes_handoff_package(self) -> None:
        output = self.root / "stage3"
        photos = self.root / "uav_photos"
        photos.mkdir()
        (photos / "DJI_0001.jpg").write_bytes(b"synthetic")
        (photos / "DJI_0002.jpg").write_bytes(b"synthetic-bytes")
        (photos / "notes.txt").write_text("not an image", encoding="utf-8")

        bundle = ortho.register_stage3_ortho(
            event_id="stage3_synthetic_ortho",
            ortho_path=self.source,
            study_area=self.area,
            target_crs="EPSG:32650",
            output_dir=output,
            source="Synthetic ortho fixture (repo test data)",
            license_id="synthetic-fixture",
            source_type="uav_orthomosaic",
            is_substitute=True,
            acquired_at=ACQUIRED,
            retrieved_at=ACQUIRED,
            quality_notes="synthetic fixture: 仅验证流程",
            limitations=("替代影像，不代表真实灾区",),
            raw_photo_dir=photos,
        )

        expected = {
            "ortho", "ortho_asset", "ortho_footprint", "ortho_valid_extent",
            "ortho_source_footprint", "ortho_clip_report", "ortho_metadata",
            "assets", "uav_raw_inventory",
        }
        self.assertTrue(expected <= set(bundle.artifacts), bundle.artifacts.keys())
        for key, path in bundle.artifacts.items():
            self.assertTrue(Path(path).is_file(), f"{key} 未落盘: {path}")

        self.assertNotEqual(bundle.report.status, "fail")
        self.assertEqual(bundle.ortho_asset.asset_id, f"{bundle.source_asset.asset_id}_clip")

        asset_payload = json.loads((output / "ortho_asset.json").read_text(encoding="utf-8"))
        validate_payload("RasterAsset", asset_payload)
        self.assertEqual(asset_payload["asset_id"], bundle.ortho_asset.asset_id)
        self.assertTrue(asset_payload["is_substitute"])

        report_payload = json.loads((output / "ortho_clip_report.json").read_text(encoding="utf-8"))
        validate_payload("RasterValidationReport", report_payload)
        self.assertTrue(report_payload["artifacts"])

        metadata_payload = json.loads((output / "ortho_metadata.json").read_text(encoding="utf-8"))
        validate_payload("ResultMeta", metadata_payload)
        self.assertEqual(metadata_payload["event_id"], "stage3_synthetic_ortho")
        self.assertEqual(metadata_payload["study_area_id"], self.area.identifier)
        self.assertEqual(metadata_payload["input_asset_ids"], [bundle.source_asset.asset_id])
        self.assertEqual(metadata_payload["parameters"]["target_crs"], "EPSG:32650")
        self.assertTrue(metadata_payload["parameters"]["is_substitute"])

        catalog = json.loads((output / "assets.json").read_text(encoding="utf-8"))
        self.assertEqual(len(catalog["assets"]), 2)
        by_id = {entry["asset"]["asset_id"]: entry for entry in catalog["assets"]}
        for entry in catalog["assets"]:
            validate_payload("RasterAsset", entry["asset"])
            validate_payload("AssetRecord", entry["record"])
        self.assertEqual(by_id[bundle.source_asset.asset_id]["record"]["status"], "acquired")
        self.assertEqual(by_id[bundle.ortho_asset.asset_id]["record"]["status"], "usable")
        self.assertEqual(
            by_id[bundle.ortho_asset.asset_id]["record"]["sha256"],
            ortho.sha256_file(bundle.ortho_asset.path),
        )

        inventory = json.loads((output / "uav_raw_inventory.json").read_text(encoding="utf-8"))
        self.assertEqual(inventory["image_count"], 2)
        self.assertEqual(inventory["suffix_counts"][".jpg"], 2)
        self.assertGreater(inventory["total_bytes"], 0)

    def test_register_stage3_ortho_requires_license_and_event(self) -> None:
        with self.assertRaises(ortho.OrthoRegistrationError) as license_error:
            ortho.register_stage3_ortho(
                event_id="event", ortho_path=self.source, study_area=self.area,
                target_crs="EPSG:32650", output_dir=self.root / "out",
                source="fixture", license_id="  ",
            )
        self.assertEqual(license_error.exception.code, "INPUT_INVALID")

        with self.assertRaises(ortho.OrthoRegistrationError) as event_error:
            ortho.register_stage3_ortho(
                event_id="", ortho_path=self.source, study_area=self.area,
                target_crs="EPSG:32650", output_dir=self.root / "out",
                source="fixture", license_id="synthetic-fixture",
            )
        self.assertEqual(event_error.exception.code, "INPUT_INVALID")

    def test_study_area_file_crs_is_used_not_guessed(self) -> None:
        area = ortho.study_area_from_file(AREA)
        self.assertEqual(area.identifier, "study_area")
        self.assertEqual(area.coordinate_reference_system, "EPSG:4326")

        with self.assertRaises(ortho.OrthoRegistrationError) as mismatch:
            ortho.study_area_from_file(AREA, coordinate_reference_system="EPSG:32650")
        self.assertEqual(mismatch.exception.code, "CRS_MISMATCH")

    def test_partial_coverage_is_reported_as_warning(self) -> None:
        """研究区大于正射覆盖时，必须给出覆盖比例警告，而不是当成“无灾情”。"""
        from pyproj import Transformer

        transformer = Transformer.from_crs("EPSG:32650", "EPSG:4326", always_xy=True)
        corners = [
            (500000.0, 4399970.0), (500060.0, 4399970.0),
            (500060.0, 4400000.0), (500000.0, 4400000.0),
        ]
        ring = [list(transformer.transform(x, y)) for x, y in corners]
        ring.append(ring[0])
        partial_area = self.root / "partial_area.geojson"
        partial_area.write_text(json.dumps({
            "type": "FeatureCollection",
            "features": [{
                "type": "Feature",
                "properties": {"name": "partial"},
                "geometry": {"type": "Polygon", "coordinates": [ring]},
            }],
        }), encoding="utf-8")

        area = ortho.study_area_from_file(partial_area, identifier="partial_area")
        source_sha = ortho.sha256_file(self.source)
        clipped = ortho.clip_to_area(
            self.asset, area, "EPSG:32650", self.root / "partial.tif", "nearest",
        )
        report = ortho.validate_clipped_ortho(
            self.asset, clipped, area, "EPSG:32650", source_sha256=source_sha,
        )

        self.assertEqual(report.status, "warning")
        self.assertLess(report.metrics["study_area_coverage"], 0.8)
        self.assertTrue(any("未覆盖" in warning for warning in report.warnings))


if __name__ == "__main__":
    unittest.main()
