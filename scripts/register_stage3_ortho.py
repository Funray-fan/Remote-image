"""阶段三 R1：登记已有无人机正射、按研究区裁切并出具质检交接件。

示例（使用仓库内合成样例，仅验证流程）：

    python scripts/register_stage3_ortho.py \
        --event-id stage3_synthetic_ortho \
        --ortho tests/fixtures/stage3_synthetic/ortho_source.tif \
        --study-area tests/fixtures/stage3_synthetic/study_area.geojson \
        --target-crs EPSG:32650 \
        --output-dir outputs/stage3_synthetic_ortho \
        --source "Synthetic ortho fixture (repo test data)" \
        --license-id synthetic-fixture \
        --source-type uav_orthomosaic --substitute

真实交接时把 ``--ortho`` 换成 R3 交付的正射 GeoTIFF，并填写
``--source/--license-id/--acquired-at/--source-url``。原始航片可用
``--raw-photos`` 附带清点结果，供 R3 的 OrthomosaicRequest 使用。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from remote_image.modules.data.ortho import (  # noqa: E402
    OrthoRegistrationError,
    register_stage3_ortho,
    study_area_from_file,
)


def _parse_time(value: str | None, label: str) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise SystemExit(f"{label} 必须带时区，例如 2026-11-20T02:30:00Z")
    return parsed


def _relative(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="阶段三 R1：无人机正射登记与按研究区裁切")
    parser.add_argument("--event-id", required=True, help="事件 ID，与后续核查/决策结果一致")
    parser.add_argument("--ortho", required=True, type=Path, help="R3 交付或公开获取的正射 GeoTIFF")
    parser.add_argument("--study-area", required=True, type=Path, help="研究区 GeoJSON/GeoPackage")
    parser.add_argument("--study-area-id", default=None, help="研究区 ID，默认取文件名")
    parser.add_argument("--study-area-crs", default=None, help="显式研究区 CRS；默认读文件")
    parser.add_argument("--target-crs", required=True, help="裁切目标投影 CRS，例如 EPSG:32650")
    parser.add_argument("--output-dir", required=True, type=Path, help="阶段三产物目录")
    parser.add_argument("--source", required=True, help="正射来源/生产工具与版本")
    parser.add_argument("--license-id", required=True, help="数据许可标识；未核实不得登记")
    parser.add_argument("--source-url", default=None, help="来源 URL 或内部凭据编号")
    parser.add_argument("--acquired-at", default=None, help="采集时间 ISO 8601（带时区）")
    parser.add_argument("--retrieved-at", default=None, help="获取/接收时间 ISO 8601（带时区）")
    parser.add_argument(
        "--source-type", default="uav_orthomosaic",
        choices=("uav_orthomosaic", "public_orthomosaic", "satellite"),
    )
    parser.add_argument(
        "--substitute", action="store_true",
        help="标记 is_substitute=true：替代/示例影像，仅验证流程",
    )
    parser.add_argument("--asset-id", default=None, help="源资产 ID，默认 <event_id>_ortho_source")
    parser.add_argument(
        "--resampling", default="nearest",
        choices=("nearest", "bilinear", "cubic", "average", "mode"),
    )
    parser.add_argument("--quality-notes", default=None)
    parser.add_argument(
        "--limitation", action="append", default=[], help="已知限制，可重复",
    )
    parser.add_argument("--catalog", default=None, type=Path, help="资产台账，默认 <output-dir>/assets.json")
    parser.add_argument("--raw-photos", default=None, type=Path, help="原始航片目录，附清点结果")
    parser.add_argument("--json", action="store_true", help="额外输出机器可读摘要")
    args = parser.parse_args(argv)

    try:
        study_area = study_area_from_file(
            args.study_area, identifier=args.study_area_id,
            coordinate_reference_system=args.study_area_crs,
        )
        bundle = register_stage3_ortho(
            event_id=args.event_id,
            ortho_path=args.ortho,
            study_area=study_area,
            target_crs=args.target_crs,
            output_dir=args.output_dir,
            source=args.source,
            license_id=args.license_id,
            source_type=args.source_type,
            is_substitute=args.substitute,
            asset_id=args.asset_id,
            acquired_at=_parse_time(args.acquired_at, "--acquired-at"),
            retrieved_at=_parse_time(args.retrieved_at, "--retrieved-at"),
            source_url=args.source_url,
            resampling=args.resampling,
            quality_notes=args.quality_notes,
            limitations=tuple(args.limitation),
            catalog_path=args.catalog,
            raw_photo_dir=args.raw_photos,
        )
    except OrthoRegistrationError as error:
        print(f"[FAIL] {error}", file=sys.stderr)
        return 1

    print(f"event_id        : {bundle.event_id}")
    print(f"study_area      : {bundle.study_area_id}")
    print(f"source_asset    : {bundle.source_asset.asset_id} ({bundle.source_asset.coordinate_reference_system})")
    print(f"ortho_asset     : {bundle.ortho_asset.asset_id} ({bundle.ortho_asset.coordinate_reference_system}, "
          f"{bundle.ortho_asset.pixel_size_m} m)")
    print(f"report_status   : {bundle.report.status}")
    print(f"valid_fraction  : {bundle.report.metrics.get('valid_fraction')}")
    print(f"area_coverage   : {bundle.report.metrics.get('study_area_coverage')}")
    print("artifacts:")
    for key, path in bundle.artifacts.items():
        print(f"  {key:22s} {_relative(path)}")
    for warning in bundle.warnings:
        print(f"[WARN] {warning}")
    if args.json:
        print(json.dumps(
            {
                "event_id": bundle.event_id,
                "source_asset_id": bundle.source_asset.asset_id,
                "ortho_asset_id": bundle.ortho_asset.asset_id,
                "report_status": bundle.report.status,
                "metrics": bundle.report.metrics,
                "warnings": list(bundle.warnings),
                "artifacts": {key: _relative(path) for key, path in bundle.artifacts.items()},
            },
            ensure_ascii=False,
            indent=2,
        ))
    return 0 if bundle.report.status != "fail" else 1


if __name__ == "__main__":
    raise SystemExit(main())
