"""Run ODM or explicitly inspect an export, register it and report three coverage metrics."""
import argparse
import json
from datetime import datetime
from pathlib import Path

from remote_image.core.contracts import OrthomosaicRequest
from remote_image.core.serialization import to_payload
from remote_image.modules.data.ortho import register_stage3_ortho, study_area_from_file
from remote_image.modules.uav.interfaces import build_orthomosaic, check_orthomosaic
from remote_image.modules.uav.stage4 import measure_aoi_coverage


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("images", "area", "out", "gcp", "checkpoints"):
        parser.add_argument("--"+key, type=Path, required=key not in {"gcp","checkpoints"})
    for key in ("event", "source", "license", "positioning", "crs"):
        parser.add_argument("--"+key, required=True)
    parser.add_argument("--acquired", type=datetime.fromisoformat, required=True)
    parser.add_argument("--reuse", action="store_true")
    parser.add_argument("--substitute", action="store_true")
    args = parser.parse_args()
    if args.acquired.tzinfo is None:
        parser.error("Acquisition time needs a timezone")
    if args.gcp and args.checkpoints and args.gcp.samefile(args.checkpoints):
        parser.error("Independent checkpoints required")
    if (args.images/"odm_orthophoto/odm_orthophoto.tif").is_file() != args.reuse:
        parser.error("Specify --reuse only for an existing export. Use raw photos alone for reconstruction.")
    area = study_area_from_file(args.area)
    args.out.mkdir(parents=True, exist_ok=False)
    raw = build_orthomosaic(OrthomosaicRequest(args.event, area, args.images, args.positioning,
        "GCP" if args.gcp else "none", args.gcp, args.out/"build"))
    registration = register_stage3_ortho(event_id=args.event, ortho_path=raw.path, study_area=area,
        target_crs=args.crs, output_dir=args.out/"registered", source=args.source, license_id=args.license,
        is_substitute=args.substitute, acquired_at=args.acquired)
    asset = registration.ortho_asset
    qa = check_orthomosaic(asset, args.checkpoints, args.crs, .80)
    coverage = measure_aoi_coverage(asset, area, args.crs)
    reports = dict(registration=registration.report, raster=qa, effective=coverage)
    payload = {key: to_payload(value) for key,value in reports.items()}
    payload.update(reused_export=args.reuse, substitute=args.substitute, manual_review_required=True)
    (args.out/"quality.json").write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding="utf8")
    for key, report in reports.items():
        print(key, report.status, report.metrics)
    return int(any(r.status == "fail" for r in reports.values()))


if __name__ == "__main__":
    raise SystemExit(main())
