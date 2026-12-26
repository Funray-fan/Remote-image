"""阶段四 R1-01 命令行：清点原片并生成平铺无重名 raw_photos/ + flight.csv。

示例（合成样例会写入临时目录；真实航片请替换参数）：

    python scripts/prepare_stage4_flight.py \
      --source-dir <原始航片目录> --output-dir outputs/<event_id>/stage4/<run_id>/flight \
      --event-id <event_id> --study-area-id <area_id> \
      --source "自采 DJI 无人机" --license-id <license> \
      --positioning-source RTK --captured-at 2026-01-15T02:30:00Z \
      --gcp <gcp_list.txt> --checkpoints <checkpoints.csv>
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from remote_image.modules.data import photos  # noqa: E402


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise SystemExit("--captured-at 必须带时区，例如 2026-01-15T02:30:00Z")
    return parsed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="阶段四 R1：航片清点、平铺去重与 flight.csv")
    parser.add_argument("--source-dir", required=True, type=Path, help="原始航片目录（可以是多层子目录）")
    parser.add_argument("--output-dir", required=True, type=Path, help="交付目录，生成 raw_photos/、flight.csv 等")
    parser.add_argument("--flight-csv", type=Path, default=None, help="默认 <output-dir>/flight.csv")
    parser.add_argument("--event-id", required=True)
    parser.add_argument("--study-area-id", required=True)
    parser.add_argument("--flight-id", default="flight-01")
    parser.add_argument("--source", required=True, help="提供方/采集说明")
    parser.add_argument("--license-id", required=True)
    parser.add_argument("--positioning-source", default="unknown", choices=sorted(photos.POSITIONING_SOURCES))
    parser.add_argument("--display-allowed", default="internal", help="公开展示范围，如 public / internal / restricted")
    parser.add_argument("--captured-at", default=None, help="航测记录采集时间（带时区），补足无 EXIF 时间的照片")
    parser.add_argument("--camera", default=None, help="相机型号，补足无 EXIF 相机字段的照片")
    parser.add_argument("--gcp", type=Path, default=None, help="参与解算的 gcp_list.txt（可选）")
    parser.add_argument("--checkpoints", type=Path, default=None, help="独立检查点 CSV（四列，可选）")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        summary = photos.prepare_flight_directory(
            args.source_dir, args.output_dir, args.flight_csv,
            event_id=args.event_id, study_area_id=args.study_area_id,
            source=args.source, license_id=args.license_id,
            flight_id=args.flight_id, positioning_source=args.positioning_source,
            display_allowed=args.display_allowed,
            captured_at=_parse_time(args.captured_at), camera=args.camera,
            gcp_path=args.gcp, checkpoints_path=args.checkpoints,
        )
    except photos.PhotoPackageError as error:
        print(f"[FAIL] {error}", file=sys.stderr)
        return 1
    print(f"status                : {summary['status']}")
    print(f"images (found)        : {summary['image_count']}")
    print(f"included / excluded   : {summary['included_count']} / {summary['excluded_count']}")
    print(f"duplicates/unreadable : {summary['duplicate_excluded']} / {summary['unreadable_excluded']}")
    print(f"reconstruction inputs : {summary['reconstruction_top_level_images']} (match={summary['counts_match']})")
    print(f"raw_photos            : {summary['raw_photos_directory']}")
    print(f"flight.csv            : {summary['flight_csv']}")
    if summary["checkpoint_count"] is not None:
        print(f"independent points    : {summary['checkpoint_count']}")
    for warning in summary["warnings"]:
        print(f"[WARN] {warning}")
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
