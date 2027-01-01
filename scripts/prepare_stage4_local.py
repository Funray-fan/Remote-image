"""Register the verified T01 crop for C1. Never feed a synthetic review to the flight."""
import argparse
import csv
import json
from pathlib import Path

from remote_image.workflows.stage4 import load_stage4_config, run_stage4
from scripts.r3_stage4_verify import MANIFEST, ROOT, accuracy, verify_file


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path.relative_to(ROOT).as_posix()


def prepare(run_id):
    source = ROOT / "work/flight4"
    registered = source / "registered"
    manifest = read(MANIFEST)
    accuracy(manifest)
    verify_file(registered / "ortho.tif", manifest["products"][1])
    with (source / "checkpoints.csv").open(encoding="utf8") as f:
        rows = list(csv.DictReader(f))
    points = manifest["observations"]
    if len(rows) != len(points):
        raise ValueError("检查点数与 T01 不一致")
    for row, point in zip(rows, points):
        xy = [float(row[k]) for k in ("reference_x", "reference_y", "measured_x", "measured_y")]
        if int(row["id"]) != point["id"] or xy != point["reference_xy"] + point["measured_xy"]:
            raise ValueError("检查点与 T01 量测记录不一致")
    catalog = read(registered / "assets.json")
    item, = [entry for entry in catalog["assets"] if entry["record"]["status"] == "usable"]
    asset = item["asset"]
    if item["record"]["sha256"] != manifest["products"][1]["sha256"]:
        raise ValueError("台账不匹配")
    base = registered.relative_to(ROOT).as_posix()
    asset.update(path=base + "/ortho.tif", footprint=base + "/ortho_footprint.geojson",
                 quality_notes="2022-05-25 采集，时区未核实。仅验收裁切区的水平位置，禁止推算高程或水深。")
    item["record"]["spatial_coverage"] = asset["footprint"]
    catalog.update(event_id="helenenschacht", assets=[item])
    case = source / "stage4"
    case.mkdir(exist_ok=True)
    config = read(ROOT / "configs/c1-stage4-uav.example.json")
    config.update(event_id=catalog["event_id"], study_area_id="road", run_id=run_id,
                  target_crs=manifest["crs"], area_path="work/flight4/area.gpkg",
                  assets_path=write(case / "assets.json", catalog),
                  ortho_asset_path=write(case / "ortho_asset.json", asset),
                  check_points_path="work/flight4/checkpoints.csv", buildings_path=None,
                  as_of="2027-01-01T10:30:00+08:00")
    write(case / "request.json", config)
    request = load_stage4_config(case / "request.json", ROOT)
    result = run_stage4(request)
    print(result.status, result.warnings)
    if result.status == "failed" or "ortho_coverage" not in result.artifacts:
        raise RuntimeError("正射验收任务失败，请检查 summary.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", default="rtk-t01")
    prepare(parser.parse_args().run_id)
