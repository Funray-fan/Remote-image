"""阶段四 R1-01：航片清点、平铺去重、flight.csv 与重建输入数核对。"""

from __future__ import annotations

import csv
import json
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from remote_image.modules.data import ortho, photos  # noqa: E402


def _make_jpeg(path: Path, color: tuple[int, int, int], exif: dict | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (32, 24), color)
    if exif:
        image.save(path, "JPEG", exif=exif)
    else:
        image.save(path, "JPEG")


def _exif(camera: str | None, when: str | None, offset: str | None, gps: bool) -> Image.Exif:
    exif = Image.Exif()
    if camera:
        exif[272] = camera
    if when or offset:
        inner: dict[int, object] = {}
        if when:
            inner[36867] = when
        if offset:
            inner[36881] = offset
        exif[0x8769] = inner
    if gps:
        exif[0x8825] = {1: "N", 2: (39.0, 0.0, 0.0), 3: "E", 4: (116.0, 0.0, 0.0)}
    return exif


class Stage4PhotoInventoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.raw = self.root / "raw"
        _make_jpeg(self.raw / "top" / "P1.jpg", (200, 10, 10), _exif("FC6310", "2025:01:02 03:04:05", "+08:00", True))
        _make_jpeg(self.raw / "nested" / "a" / "P2.jpg", (10, 200, 10), _exif("FC6310", "2025:01:02 03:04:06", "+08:00", False))
        _make_jpeg(self.raw / "nested" / "a" / "P3.jpg", (10, 10, 200))
        _make_jpeg(self.raw / "nested" / "b" / "P2.jpg", (50, 50, 50))
        duplicate_dir = self.raw / "zz_dup"
        duplicate_dir.mkdir(parents=True)
        shutil.copyfile(self.raw / "top" / "P1.jpg", duplicate_dir / "P1_copy.jpg")
        broken = self.raw / "broken" / "BAD.jpg"
        broken.parent.mkdir(parents=True)
        broken.write_bytes(b"this is not a jpeg")
        (self.raw / "notes.txt").write_text("not an image", encoding="utf-8")
        self.out = self.root / "flight_package"

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_inventory_reports_readability_duplicates_and_missing_items(self) -> None:
        report = ortho.inventory_raw_photos(self.raw)

        self.assertEqual(report["image_count"], 6)
        self.assertEqual(report["readable_count"], 5)
        self.assertEqual(report["unreadable_count"], 1)
        self.assertEqual(report["unique_image_count"], 4)
        self.assertEqual(report["duplicate_image_count"], 1)
        self.assertEqual(report["gps_tagged_images"], 2)
        self.assertEqual(report["camera_models"], ["FC6310"])
        self.assertEqual(report["suffix_counts"], {".jpg": 6})
        self.assertEqual(report["top_level_image_count"], 0)
        self.assertEqual(report["nested_image_count"], 6)
        self.assertEqual(report["missing"]["gps_tag"], 3)
        self.assertEqual(report["missing"]["camera_model"], 2)
        # P3 与 nested/b/P2.jpg（无 EXIF 时间）缺带时区采集时间
        self.assertEqual(report["missing"]["captured_at_timezone_aware"], 2)
        self.assertTrue(report["warnings"])
        self.assertEqual(len(report["duplicate_groups"]), 1)
        self.assertEqual(report["duplicate_groups"][0]["count"], 2)
        by_name = {(item["relative_path"]): item for item in report["images"]}
        self.assertEqual(by_name["top/P1.jpg"]["captured_at"], "2025-01-02T03:04:05+08:00")
        self.assertEqual(by_name["top/P1.jpg"]["camera_model"], "FC6310")
        self.assertTrue(by_name["top/P1.jpg"]["gps_present"])
        self.assertFalse(by_name["broken/BAD.jpg"]["readable"])
        self.assertTrue(by_name["broken/BAD.jpg"]["error"])

    def test_prepare_flight_directory_flattens_dedupes_and_balances_counts(self) -> None:
        summary = photos.prepare_flight_directory(
            self.raw, self.out,
            event_id="synthetic_flight_event", study_area_id="synthetic_area",
            source="synthetic fixture", license_id="synthetic-fixture",
            flight_id="flight-01", positioning_source="GNSS",
            display_allowed="internal",
            captured_at=datetime(2025, 1, 2, 3, 4, 5, tzinfo=timezone(timedelta(hours=8))),
        )

        flat = self.out / "raw_photos"
        names = sorted(path.name for path in flat.iterdir() if path.is_file())
        self.assertEqual(len(names), 4, names)
        self.assertEqual(len({name.casefold() for name in names}), 4, "平铺后文件名不得重名")
        self.assertIn("P1.jpg", names)
        self.assertIn("P2__2.jpg", names, "不同目录的同名文件应自动改名而不是互相覆盖")
        self.assertFalse(any(path.is_dir() for path in flat.iterdir()))

        self.assertEqual(summary["image_count"], 6)
        self.assertEqual(summary["included_count"], 4)
        self.assertEqual(summary["excluded_count"], 2)
        self.assertEqual(summary["duplicate_excluded"], 1)
        self.assertEqual(summary["unreadable_excluded"], 1)
        self.assertTrue(summary["counts_match"])
        self.assertEqual(summary["reconstruction_top_level_images"], 4)
        self.assertEqual(summary["status"], "pass")

        with (self.out / "flight.csv").open("r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            self.assertEqual(tuple(reader.fieldnames or ()), photos.FLIGHT_CSV_COLUMNS)
            rows = list(reader)
        self.assertEqual(len(rows), 6)
        included = [row for row in rows if row["included"] == "true"]
        excluded = [row for row in rows if row["included"] == "false"]
        self.assertEqual(len(included), 4)
        self.assertEqual(len(excluded), 2)
        duplicate_row = next(row for row in excluded if row["exclusion_reason"].startswith("duplicate of"))
        unreadable_row = next(row for row in excluded if row["exclusion_reason"].startswith("unreadable"))
        self.assertEqual(duplicate_row["filename"], "")
        self.assertIn("P1", duplicate_row["exclusion_reason"])
        self.assertEqual(unreadable_row["filename"], "")
        for row in rows:
            self.assertEqual(row["event_id"], "synthetic_flight_event")
            self.assertEqual(row["flight_id"], "flight-01")
            self.assertEqual(row["license_id"], "synthetic-fixture")
            self.assertEqual(row["positioning_source"], "GNSS")
        for row in included:
            self.assertTrue((flat / row["filename"]).is_file())
            self.assertEqual(photos._sha256(flat / row["filename"]), row["sha256"])
            self.assertTrue(row["captured_at"], "操作记录采集时间应补足缺 EXIF 时间的照片")

        # 原始目录不被改动：原件仍在子目录中
        self.assertTrue((self.raw / "top" / "P1.jpg").is_file())
        self.assertTrue((self.raw / "broken" / "BAD.jpg").is_file())
        written = json.loads((self.out / "photo_inventory.json").read_text(encoding="utf-8"))
        self.assertEqual(written["event_id"], "synthetic_flight_event")
        self.assertEqual(written["inventory"]["readable_count"], 5)
        self.assertEqual(written["flight"]["included_count"], 4)

    def test_gcp_and_independent_checkpoints_must_not_be_the_same_points(self) -> None:
        gcp = self.root / "gcp_list.txt"
        gcp.write_text(
            "EPSG:32650\n500000.0 4399970.0 10.0 100.0 100.0 0.0 IMG_0001.JPG\n",
            encoding="utf-8",
        )
        checkpoints = self.root / "checkpoints.csv"
        checkpoints.write_text(
            "reference_x,reference_y,measured_x,measured_y\n"
            "500010,4399990,500010.4,4399990.2\n"
            "500020,4399980,500020.1,4399980.3\n",
            encoding="utf-8",
        )
        summary = photos.prepare_flight_directory(
            self.raw, self.out, event_id="evt", study_area_id="area",
            source="synthetic", license_id="synthetic-fixture",
            gcp_path=gcp, checkpoints_path=checkpoints,
        )
        self.assertTrue((self.out / "gcp_list.txt").is_file())
        self.assertTrue((self.out / "checkpoints.csv").is_file())
        self.assertEqual(summary["checkpoint_count"], 2)
        self.assertTrue(any("少于建议的最少 5 个" in warning for warning in summary["warnings"]))

        reused = self.root / "checkpoints_reused.csv"
        reused.write_text(
            "reference_x,reference_y,measured_x,measured_y\n"
            "500000,4399970,500000.1,4399970.1\n",
            encoding="utf-8",
        )
        with self.assertRaises(photos.PhotoPackageError) as raised:
            photos.prepare_flight_directory(
                self.raw, self.root / "out2", event_id="evt", study_area_id="area",
                source="synthetic", license_id="synthetic-fixture",
                gcp_path=gcp, checkpoints_path=reused,
            )
        self.assertEqual(raised.exception.code, "INPUT_INVALID")
        self.assertIn("控制点", str(raised.exception))

    def test_reconciliation_detects_extra_top_level_and_nested_images(self) -> None:
        photos.prepare_flight_directory(
            self.raw, self.out, event_id="evt", study_area_id="area",
            source="synthetic", license_id="synthetic-fixture",
        )
        flat = self.out / "raw_photos"
        _make_jpeg(flat / "EXTRA.jpg", (1, 2, 3))
        nested = flat / "sub" / "HIDDEN.jpg"
        _make_jpeg(nested, (4, 5, 6))

        result = photos.reconcile_reconstruction_inputs(flat, self.out / "flight.csv")

        self.assertEqual(result["status"], "warning")
        self.assertEqual(result["included_rows"], 4)
        self.assertEqual(result["top_level_images"], 5)
        self.assertIn("EXTRA.jpg", result["unlisted_in_directory"])
        self.assertTrue(any("子目录" in warning for warning in result["warnings"]))

    def test_empty_directory_is_refused_and_missing_directory_reported(self) -> None:
        empty = self.root / "empty"
        empty.mkdir()
        report = ortho.inventory_raw_photos(empty)
        self.assertEqual(report["image_count"], 0)
        self.assertTrue(any("空目录" in warning for warning in report["warnings"]))
        with self.assertRaises(photos.PhotoPackageError) as raised:
            photos.prepare_flight_directory(
                empty, self.root / "out_empty", event_id="e", study_area_id="a",
                source="synthetic", license_id="synthetic-fixture",
            )
        self.assertEqual(raised.exception.code, "INPUT_MISSING")

        with self.assertRaises(photos.PhotoPackageError) as missing:
            ortho.inventory_raw_photos(self.root / "does_not_exist")
        self.assertEqual(missing.exception.code, "INPUT_MISSING")

    def test_license_is_required(self) -> None:
        with self.assertRaises(photos.PhotoPackageError) as raised:
            photos.prepare_flight_directory(
                self.raw, self.out, event_id="e", study_area_id="a",
                source="synthetic", license_id="  ",
            )
        self.assertEqual(raised.exception.code, "INPUT_INVALID")


if __name__ == "__main__":
    unittest.main()
