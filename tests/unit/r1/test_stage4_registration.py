"""阶段四 R1：同名点配准核查与配准检查图测试。"""

from __future__ import annotations

import csv
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from remote_image.core.contracts import RasterAsset  # noqa: E402
from remote_image.modules.data import registration  # noqa: E402

ORTHO = ROOT / "tests" / "fixtures" / "stage3_synthetic" / "ortho_source.tif"
# 均位于合成正射的有效像元内（它有一条横向 NoData 带：y≈4399988..4399986 无效）
GOOD_POINTS = [
    (500004.0, 4399995.0),
    (500035.0, 4399995.0),
    (500020.0, 4399972.0),
    (500004.0, 4399972.0),
    (500030.0, 4399990.0),
]


def _write_points(path: Path, points, offsets=None) -> None:
    offsets = offsets or [(0.0, 0.0)] * len(points)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(registration.CHECKPOINT_COLUMNS)
        for (x, y), (dx, dy) in zip(points, offsets):
            writer.writerow([x, y, x + dx, y + dy])


class Stage4RegistrationCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.ortho = RasterAsset(
            "synthetic_ortho", ORTHO, None, "synthetic fixture", "EPSG:32650", 0.1,
            ("R", "G", "B"), source_type="uav_orthomosaic", is_substitute=True,
        )

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_zero_offset_points_pass_and_write_report_and_figure(self) -> None:
        points = self.root / "checkpoints.csv"
        _write_points(points, GOOD_POINTS)
        out = self.root / "out"

        report = registration.check_registration_points(self.ortho, points, "EPSG:32650", output_dir=out)

        self.assertEqual(report.status, "pass", report.warnings)
        self.assertEqual(report.metrics["point_count"], 5)
        self.assertEqual(report.metrics["evaluable_point_count"], 5)
        self.assertEqual(report.metrics["target_crs"], "EPSG:32650")
        self.assertAlmostEqual(report.metrics["rmse_m"], 0.0, places=6)
        self.assertAlmostEqual(report.metrics["max_error_m"], 0.0, places=6)
        self.assertEqual(report.metrics["outside_valid_extent_rows"], [])
        report_file = out / "registration_check.json"
        figure = out / "registration_check.png"
        self.assertTrue(report_file.is_file() and figure.is_file())
        payload = json.loads(report_file.read_text(encoding="utf-8"))
        self.assertEqual(payload["schema_version"], "2.0")
        self.assertEqual(payload["metrics"]["point_count"], 5)
        self.assertEqual(report.artifacts["registration_check"], report_file)
        self.assertEqual(report.artifacts["registration_check_figure"], figure)

    def test_known_offsets_give_expected_residuals(self) -> None:
        points = self.root / "checkpoints.csv"
        offsets = [(0.3, 0.4)] * len(GOOD_POINTS)
        _write_points(points, GOOD_POINTS, offsets)

        report = registration.check_registration_points(self.ortho, points, "EPSG:32650")

        self.assertAlmostEqual(report.metrics["rmse_m"], 0.5, places=6)
        self.assertAlmostEqual(report.metrics["max_error_m"], 0.5, places=6)
        self.assertAlmostEqual(report.metrics["mean_dx_m"], 0.3, places=6)
        self.assertAlmostEqual(report.metrics["mean_dy_m"], 0.4, places=6)
        self.assertEqual(report.metrics["central_point_count"] + report.metrics["edge_point_count"], 5)

    def test_point_in_nodata_stripe_is_reported_as_unjudgeable(self) -> None:
        points = self.root / "checkpoints.csv"
        rows = GOOD_POINTS + [(500020.0, 4399987.5)]
        _write_points(points, rows)

        report = registration.check_registration_points(self.ortho, points, "EPSG:32650")

        self.assertEqual(report.metrics["point_count"], 6)
        self.assertEqual(report.metrics["evaluable_point_count"], 5)
        self.assertEqual(report.metrics["outside_valid_extent_rows"], [6])
        self.assertTrue(any("无法判读" in warning for warning in report.warnings))

    def test_gcp_coordinates_cannot_be_reused_as_checkpoints(self) -> None:
        points = self.root / "checkpoints.csv"
        _write_points(points, GOOD_POINTS)
        gcp = self.root / "gcp_list.txt"
        gcp.write_text("EPSG:32650\n500004.0 4399995.0 10.0 100 100 0 IMG_0001.JPG\n", encoding="utf-8")

        with self.assertRaises(registration.RegistrationCheckError) as raised:
            registration.check_registration_points(self.ortho, points, "EPSG:32650", gcp_path=gcp)
        self.assertEqual(raised.exception.code, "INPUT_INVALID")

    def test_too_few_points_warn_and_bad_crs_or_columns_are_rejected(self) -> None:
        few = self.root / "few.csv"
        _write_points(few, GOOD_POINTS[:2])
        report = registration.check_registration_points(self.ortho, few, "EPSG:32650")
        self.assertEqual(report.status, "warning")
        self.assertTrue(any("少于建议" in warning for warning in report.warnings))

        with self.assertRaises(registration.RegistrationCheckError) as geographic:
            registration.check_registration_points(self.ortho, few, "EPSG:4326")
        self.assertEqual(geographic.exception.code, "INPUT_INVALID")

        bad_columns = self.root / "bad.csv"
        bad_columns.write_text("reference_x,reference_y\n1,2\n", encoding="utf-8")
        with self.assertRaises(ValueError) as missing:
            registration.check_registration_points(self.ortho, bad_columns, "EPSG:32650")
        self.assertIn("缺少列", str(missing.exception))


if __name__ == "__main__":
    unittest.main()
