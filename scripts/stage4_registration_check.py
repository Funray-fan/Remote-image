"""阶段四 R1 命令行：同名点配准核查（report + 配准检查图）。

示例：
    python scripts/stage4_registration_check.py \
      --ortho outputs/<event_id>/stage4/<run_id>/ortho.tif \
      --asset-id <ortho asset_id> --checkpoints checkpoints.csv \
      --target-crs EPSG:32650 --output-dir outputs/<event_id>/stage4/<run_id>/registration \
      [--gcp gcp_list.txt]

检查点四列：reference_x, reference_y, measured_x, measured_y，同一米制投影。
无独立检查点时本命令不产出残差；不得用参与解算的 GCP 冒充检查点。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from remote_image.core.contracts import RasterAsset  # noqa: E402
from remote_image.modules.data import registration  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="阶段四 R1：同名点配准核查")
    parser.add_argument("--ortho", required=True, type=Path, help="已登记/裁切的正射 GeoTIFF")
    parser.add_argument("--asset-id", default="ortho")
    parser.add_argument("--checkpoints", required=True, type=Path)
    parser.add_argument("--target-crs", required=True)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--gcp", type=Path, default=None, help="参与解算的 GCP；用于拒绝用其冒充检查点")
    parser.add_argument("--min-points", type=int, default=5)
    parser.add_argument("--no-figure", action="store_true")
    args = parser.parse_args(argv)
    asset = RasterAsset(
        asset_id=args.asset_id, path=args.ortho, acquired_at=None, source="command line",
        coordinate_reference_system=args.target_crs, pixel_size_m=None, bands=(),
        source_type="uav_orthomosaic", is_substitute=False, quality_notes=None,
    )
    try:
        report = registration.check_registration_points(
            asset, args.checkpoints, args.target_crs, output_dir=args.output_dir,
            gcp_path=args.gcp, minimum_points=args.min_points, draw_figure=not args.no_figure,
        )
    except (registration.RegistrationCheckError, ValueError) as error:
        print(f"[FAIL] {error}", file=sys.stderr)
        return 1
    print(f"status            : {report.status}")
    for key in ("target_crs", "point_count", "evaluable_point_count", "rmse_m", "max_error_m",
                "mean_dx_m", "mean_dy_m", "central_point_count", "edge_point_count"):
        print(f"{key:18s}: {report.metrics.get(key)}")
    if report.metrics.get("outside_valid_extent_rows"):
        print(f"unjudgeable rows  : {report.metrics['outside_valid_extent_rows']}")
    for warning in report.warnings:
        print(f"[WARN] {warning}")
    print(json.dumps({key: str(path) for key, path in report.artifacts.items()}, ensure_ascii=False))
    return 0 if report.status != "fail" else 1


if __name__ == "__main__":
    raise SystemExit(main())
