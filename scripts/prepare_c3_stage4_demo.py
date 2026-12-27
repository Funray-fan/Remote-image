"""Create a portable synthetic Stage 4 case and run the C1 handoffs."""

import argparse
import csv
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil

import geopandas as gpd
import rasterio
from shapely.geometry import LineString, Point, box

from remote_image.core.contracts import AssetRecord, RasterAsset
from remote_image.core.serialization import to_payload
from remote_image.modules.data.ortho import sha256_file
from remote_image.workflows.stage4 import load_stage4_config, run_stage4

CRS = "EPSG:32650"
STUDY = "ortho_area"
AS_OF = "2026-12-09T10:00:00+08:00"


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def prepare(root: Path, case_dir: Path):
    root = root.resolve()
    case_dir = (root / case_dir).resolve()
    if not case_dir.is_relative_to(root / "work"):
        raise ValueError("演示输入应写入本项目 work/ 子目录")
    case_dir.mkdir(parents=True, exist_ok=False)
    fixture = root / "tests/fixtures/stage3_synthetic"
    candidate = case_dir / "输入资料"
    candidate.mkdir()
    rel = lambda path: path.relative_to(root).as_posix()
    area = gpd.GeoDataFrame(geometry=[box(500003, 4399974, 500036, 4399995)], crs=CRS)
    buildings = gpd.GeoDataFrame({"building_id": ["B-01", "B-02"], "study_area_id": [STUDY] * 2},
        geometry=[box(500011, 4399985, 500015, 4399989), box(500023, 4399983, 500027, 4399986)], crs=CRS)
    start, mid, goal = (500006, 4399990), (500020, 4399990), (500034, 4399990)
    lower_left, lower_right = (500006, 4399980), (500034, 4399980)
    roads = gpd.GeoDataFrame(
        {"edge_id": ["AB", "BC", "AD", "DE", "EC"], "status": ["open"] * 5, "confirmation": ["confirmed"] * 5, "one_way": [0] * 5, "speed_kmh": [30.0] * 5},
        geometry=[LineString(points) for points in ((start, mid), (mid, goal), (start, lower_left),
                                                   (lower_left, lower_right), (lower_right, goal))],
        crs=CRS,
    )
    points = gpd.GeoDataFrame({"point_id": ["BASE", "TARGET"], "point_type": ["rescue_base", "target"]},
                              geometry=[Point(start), Point(goal)], crs=CRS)
    for name, frame in (("area", area), ("buildings", buildings), ("roads", roads), ("points", points)):
        frame.to_file(candidate / f"{name}.gpkg", index=False)

    raster = fixture / "ortho_source.tif"
    ortho = RasterAsset(
        "demo-ortho", Path(rel(raster)), datetime(2026, 11, 20, tzinfo=timezone.utc),
        "合成正射样本", CRS, 0.1, ("R", "G", "B"), source_type="uav_orthomosaic", is_substitute=True,
    )
    # Registered satellite-like test fixtures exercise the UI and alignment gate with zero model calls.
    pre = replace(ortho, asset_id="demo-pre", source="合成灾前卫星网格",
                  source_type="satellite", acquired_at=datetime(2026, 11, 19, tzinfo=timezone.utc))
    post_path = candidate / "satellite_post.tif"
    with rasterio.open(raster) as source:
        pixels = source.read()
        # Different pixels in the same georeferenced window for the paired review demo.
        pixels[:3, 140:168, 230:265] = 175
        with rasterio.open(post_path, "w", **source.profile) as target:
            target.write(pixels)
            target.write_mask(source.dataset_mask())
    post = replace(pre, asset_id="demo-post", path=Path(rel(post_path)),
                   source="合成灾后卫星网格", acquired_at=ortho.acquired_at)
    ortho_json = write_json(candidate / "ortho_asset.json", to_payload(ortho))

    def catalog(event, assets):
        entries = []
        for asset in assets:
            record = AssetRecord(asset.asset_id, None, None, "synthetic-fixture",
                                 sha256_file(root / asset.path), asset.path.as_posix(),
                                 (asset.acquired_at, asset.acquired_at), "usable")
            entries.append({"asset": to_payload(asset), "record": to_payload(record)})
        return write_json(candidate / f"{event}-assets.json", {
            "schema_version": "2.0", "event_id": event, "updated_at": AS_OF, "assets": entries,
        })

    base = json.loads((root / "configs/c1-stage4-uav.example.json").read_text(encoding="utf-8"))
    event_prefix = case_dir.name.replace("-", "_")
    if not event_prefix.isascii() or not event_prefix.replace("_", "").isalnum():
        raise ValueError("演示目录末级名称只使用英文字母、数字、下划线和短横线")
    uav, sat = f"{event_prefix}_uav", f"{event_prefix}_sat"
    files = {key: rel(candidate / f"{name}.gpkg") for key, name in (
        ("area_path", "area"), ("buildings_path", "buildings"),
        ("roads_path", "roads"), ("rescue_points_path", "points"),
    )}
    template = {**base, **files, "event_id": uav, "run_id": "template",
                "assets_path": rel(catalog(uav, (ortho,))), "ortho_asset_path": rel(ortho_json)}
    satellite = {**template, "event_id": sat, "mode": "satellite_pair", "run_id": "preview",
                 "assets_path": rel(catalog(sat, (pre, post))), "ortho_asset_path": None,
                 "pre_event_id": pre.asset_id, "post_satellite_id": post.asset_id,
                 "roads_path": None, "rescue_points_path": None}
    requests = {"template": template, "satellite": satellite}
    for name, request in requests.items():
        write_json(case_dir / f"{name}.json", request)
    raw_dir = candidate / "航片"
    raw_dir.mkdir()
    (raw_dir / "flight.csv").write_text(
        f"event_id,study_area_id,included,captured_at,source,license_id\n"
        f"{uav},{STUDY},true,2026-11-20T00:00:00Z,合成航片清单,synthetic-fixture\n",
        encoding="utf-8",
    )
    raw_request = {
        **template, "run_id": "raw-engine-check", "ortho_asset_path": None,
        "orthomosaic_request": {
            "schema_version": "2.0", "event_id": uav,
            "study_area": {"identifier": STUDY, "boundary": template["area_path"], "coordinate_reference_system": CRS},
            "image_directory": rel(raw_dir), "positioning_source": "unknown", "control_source": "none",
            "ground_control_points": None, "output_dir": f"outputs/{uav}/stage4/raw-engine-check/odm",
        },
    }
    write_json(case_dir / "raw.json", raw_request)
    return uav, sat


def fill_synthetic_review(template: Path, destination: Path, *, close_all=False) -> None:
    evidence = destination.with_suffix(".txt")
    evidence.write_text("合成功能场景。判读标签为预设值，仅用于验证交接和界面。\n", encoding="utf-8")
    with template.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        rows = list(reader)
        fields = reader.fieldnames
    for row in rows:
        row["reviewer_id"] = "demo"
        if row["object_id"] == "B-02" or row["object_id"] in (("BC:0", "EC:0") if close_all else ("BC:0",)):
            row.update(review_status="reviewed", confirmation="confirmed", evidence_uri=evidence.name,
                       reviewed_at="2026-12-09T08:00:00+08:00",
                       damage_class="major-damage" if row["object_type"] == "building" else "",
                       road_status="blocked" if row["object_type"] == "road" else "")
    with destination.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    shutil.copyfile(template.with_suffix(".manifest.json"), destination.with_suffix(".manifest.json"))


def run_demo(root: Path, case_dir: Path):
    first = run_stage4(load_stage4_config(case_dir / "template.json", root))
    template = root / first.artifacts["review_template"]
    request = json.loads((case_dir / "template.json").read_text(encoding="utf-8"))
    for variant in ("reviewed", "unreachable"):
        output = case_dir / variant
        output.mkdir()
        review = output / "review.csv"
        fill_synthetic_review(template, review, close_all=variant == "unreachable")
        followup = write_json(case_dir / f"{variant}.json", {
            **request, "run_id": variant, "review_path": review.relative_to(root).as_posix(),
        })
        result = run_stage4(load_stage4_config(followup, root))
        if "after_decision" not in result.artifacts:
            raise RuntimeError(f"合成决策步骤未完成：{result.warnings}")
    run_stage4(load_stage4_config(case_dir / "satellite.json", root))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", default="work/c3_stage4_demo", type=Path)
    parser.add_argument("--prepare-only", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    prepare(root, args.directory)
    if not args.prepare_only:
        run_demo(root, (root / args.directory).resolve())


if __name__ == "__main__":
    main()
