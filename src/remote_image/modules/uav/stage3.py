"""Orthophoto handoff and optional OpenDroneMap command adapter."""

import json
import os
import shutil
import subprocess
from pathlib import Path
from time import monotonic
from uuid import uuid4

import numpy as np
import pandas as pd
import rasterio
from pyproj import CRS

from remote_image.core.contracts import CheckItem, OrthomosaicQualityReport, RasterAsset


def build_orthomosaic(request):
    started = monotonic()
    request.output_dir.mkdir(parents=True, exist_ok=True)
    run = request.output_dir / ("odm_" + uuid4().hex)
    run.mkdir()
    record = dict(event_id=request.event_id, area=request.study_area.identifier,
                  positioning=request.positioning_source, control=request.control_source,
                  gcp=str(request.ground_control_points) if request.ground_control_points else None,
                  photos=[], engine_version=os.getenv("REMOTE_IMAGE_ODM_VERSION"), mode="reuse")
    try:
        asset = _build(request, run, record)
        record.update(status="success", output=str(asset.path))
        return asset
    except Exception as error:
        record.update(status="failed", reason=str(error))
        raise
    finally:
        record.update(elapsed_seconds=monotonic()-started, photo_count=len(record["photos"]))
        (run / "build.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf8")


def _build(request, project, record):
    source = request.image_directory / "odm_orthophoto/odm_orthophoto.tif"
    if not source.is_file():
        record["mode"] = "reconstruct"
        command = json.loads(os.environ.get("REMOTE_IMAGE_ODM_COMMAND", "[]"))
        if not isinstance(command, list) or not command or not all(isinstance(arg, str) for arg in command):
            raise ValueError("Provide an ODM export or set REMOTE_IMAGE_ODM_COMMAND to a JSON command prefix")

        images = project / "images"
        images.mkdir(parents=True)
        photos = [p for p in request.image_directory.iterdir() if p.suffix.lower() in {".jpg", ".jpeg", ".png", ".tif", ".tiff"}]
        photos = sorted(p for p in photos if p.is_file())
        record["photos"] = [p.name for p in photos]
        if any(p.is_dir() and p != request.output_dir for p in request.image_directory.iterdir()):
            raise ValueError("Use R1 flat raw_photos directory")
        if len(photos) < 3:
            raise ValueError("Photogrammetry requires at least three overlapping photographs")
        for photo in photos:
            shutil.copy2(photo, images / photo.name)
        if request.ground_control_points:
            shutil.copy2(request.ground_control_points, project / "gcp_list.txt")
        record["command"] = [*command, "--project-path", str(project.parent.absolute()), project.name]
        with (project / "odm.log").open("wb") as log:
            subprocess.run(record["command"], stdout=log, stderr=subprocess.STDOUT,
                           check=True, timeout=24*60*60)
        source = project / "odm_orthophoto/odm_orthophoto.tif"
    request.output_dir.mkdir(parents=True, exist_ok=True)
    destination = request.output_dir / ("ortho_" + uuid4().hex + ".tif")
    shutil.copy2(source, destination)
    for suffix in (".msk", ".aux.xml"):
        if Path(str(source) + suffix).is_file():
            shutil.copy2(str(source) + suffix, str(destination) + suffix)
    with rasterio.open(destination) as src:
        if src.crs is None:
            raise ValueError("Orthophoto has no CRS")
        pixel_size = abs(src.res[0]) if src.crs.is_projected and CRS(src.crs).axis_info[0].unit_conversion_factor == 1 else None
        return RasterAsset(asset_id=f"{request.event_id}-ortho-{destination.stem}",
            path=destination, acquired_at=None, source="OpenDroneMap export",
            coordinate_reference_system=str(src.crs), pixel_size_m=pixel_size,
            source_type="uav_orthomosaic",
            quality_notes=f"positioning={request.positioning_source}; control={request.control_source}; acquisition time unverified")


def check_orthomosaic(asset, check_points, target_crs, min_coverage):
    if not 0 <= min_coverage <= 1:
        raise ValueError("min_coverage must be between zero and one")
    checks, warnings, metrics = [], [], {}
    with rasterio.open(asset.path) as src:
        same = src.crs is not None and src.crs == CRS.from_user_input(target_crs)
        checks.append(CheckItem("crs", "pass" if same else "fail", target_crs, str(src.crs), "Orthophoto CRS"))
        valid, total = 0, 0
        for _, window in src.block_windows(1):
            mask = src.dataset_mask(window=window)
            valid += int(np.count_nonzero(mask))
            total += mask.size
        coverage = valid / total if total else 0
        metrics.update(valid_pixel_fraction=coverage, invalid_pixel_count=total-valid)
        checks.append(CheckItem("valid_pixels", "pass" if coverage >= min_coverage else "fail",
            min_coverage, coverage, "Valid pixels within the raster footprint"))
        metrics["bounds"] = list(src.bounds)
    if asset.footprint:
        warnings.append("Study-area coverage must also be checked against the event boundary.")
    warnings.append("Pixel validity measures raster holes; seam quality requires visual inspection.")
    if check_points:
        frame = pd.read_csv(check_points)
        required = {"reference_x", "reference_y", "measured_x", "measured_y"}
        if not required.issubset(frame.columns) or frame.empty:
            raise ValueError("Checkpoint CSV requires independent reference_x/y and measured_x/y in target CRS")
        crs = CRS.from_user_input(target_crs)
        if not crs.is_projected or any(axis.unit_conversion_factor != 1 for axis in crs.axis_info):
            raise ValueError("Checkpoint accuracy requires a metre CRS")
        values = frame[list(required)].to_numpy(dtype=float)
        if not np.isfinite(values).all():
            raise ValueError("Checkpoint coordinates must be finite")
        errors = (frame.reference_x-frame.measured_x)**2 + (frame.reference_y-frame.measured_y)**2
        metrics.update(checkpoint_count=len(frame), horizontal_rmse_m=float(np.sqrt(errors.mean())))
        refs = frame[["reference_x", "reference_y"]].drop_duplicates()
        metrics["unique_checkpoints"] = len(refs)
        if len(refs) < 5 or metrics["horizontal_rmse_m"] > 1 or not same:
            warnings.append("Checkpoint criteria unmet. Restrict matching to manual review.")
        else:
            warnings.append("Verify checkpoint independence and spatial distribution before automatic matching.")
    else:
        metrics["horizontal_rmse_m"] = None
        warnings.append("Absolute positional accuracy is unknown without independent checkpoints.")
    return OrthomosaicQualityReport(status="fail" if any(c.status=="fail" for c in checks) else "warning",
        checks=tuple(checks), metrics=metrics, warnings=tuple(warnings), artifacts={"orthomosaic": asset.path})
