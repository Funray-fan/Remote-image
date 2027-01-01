"""Recalculate published T01 measurements and optionally check the original local files."""
import argparse
import hashlib
import json
import math
import shutil
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data/manifests/r3_stage4_helenenschacht.json"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify_file(path, item):
    require(path.stat().st_size == item["bytes"], f"Size mismatch: {path}")
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(chunk)
    require(sha.hexdigest() == item["sha256"], f"SHA-256 mismatch: {path}")


def inputs(data, root, download):
    for item in data["inputs"]:
        name = item["file"]
        mapped = data["input_mapping"]
        path = root / (mapped[name] if name in mapped else mapped["images/"] + Path(name).name)
        if download and not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_suffix(path.suffix + ".part")
            with urlopen(data["download"] + name, timeout=120) as response, temp.open("wb") as out:
                shutil.copyfileobj(response, out)
            verify_file(temp, item)
            temp.replace(path)
        verify_file(path, item)
    print("Verified input files:", len(data["inputs"]))


def accuracy(data):
    points = data["observations"]
    require(len(points) == 5 and {p["id"] for p in points} == set(range(1, 6)), "Expected CP 1-5")
    require(len({tuple(p["reference_xy"]) for p in points}) == 5, "Duplicate checkpoint")
    require(data["ground_control_points_used"] == 0, "Expected an RTK-only run")
    errors = [math.dist(p["reference_xy"], p["measured_xy"]) for p in points]
    rmse = math.sqrt(sum(e * e for e in errors) / len(errors))
    print(f"Recorded coordinates: RMSE {rmse:.6f} m, max {max(errors):.6f} m")
    require(rmse <= 1 and round(rmse, 3) == 0.147, "T01 measurement mismatch")


def raster(data, path, standard):
    import rasterio
    from shapely.geometry import box
    from remote_image.core.contracts import RasterAsset, StudyArea
    from remote_image.modules.uav.interfaces import check_orthomosaic
    from remote_image.modules.uav.stage4 import measure_aoi_coverage

    verify_file(path, data["products"][int(standard)])
    crs = data["crs"]
    area = StudyArea("road", box(*data["aoi_bounds"]).wkt, crs)
    asset = RasterAsset("t01", path, None, data["source"], crs,
                        source_type="public_orthomosaic", is_substitute=True)
    with rasterio.open(path) as src:
        require(src.crs == rasterio.crs.CRS.from_string(crs), "Unexpected CRS")
        if not standard:
            for point in data["observations"]:
                x, y = point["pixel_xy"]
                xy = src.xy(y, x)
                require(math.dist(xy, point["measured_xy"]) < 1e-6, "Pixel-to-map mismatch")
    ratio = measure_aoi_coverage(asset, area, crs).metrics["valid_ratio"]
    valid = check_orthomosaic(asset, None, crs, 0.8).metrics["valid_pixel_fraction"]
    print(f"{path.name}: AOI {ratio:.5%}, raster {valid:.5%}, raster threshold met: {valid >= .8}")
    require(round(ratio, 5) == (0.99975 if standard else 1.0), "AOI mismatch")
    require(round(valid, 5) == (0.99968 if standard else 0.70111), "Pixel fraction mismatch")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, help="Local directory containing raw/, hel.csv and hel.txt")
    parser.add_argument("--download", action="store_true", help="Fetch missing files into --inputs")
    parser.add_argument("--full", type=Path, help="Original full TIFF, not a new reconstruction")
    parser.add_argument("--standard", type=Path, help="Original registered TIFF")
    args = parser.parse_args()
    data = json.loads(MANIFEST.read_text(encoding="utf8"))
    accuracy(data)
    if args.download and not args.inputs:
        parser.error("--download requires --inputs")
    if args.inputs:
        inputs(data, args.inputs, args.download)
    for path, standard in [(args.full, False), (args.standard, True)]:
        if path:
            raster(data, path, standard)
