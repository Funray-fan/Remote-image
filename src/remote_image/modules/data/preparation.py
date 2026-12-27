"""阶段四 R1-04：为两期影像建立共同网格与联合有效掩膜。

``prepare_pair`` 把灾前、灾后两幅栅格投到调用方给定的 ``GridSpec`` 上：
同一 CRS、同一仿射变换、同一宽高；输出 ``pre_event.tif``、``post_event.tif``、
``valid_mask.tif`` 与 ``preparation.json``。联合有效像元 = 两期各自有效掩膜
（NoData/内部掩膜，按最近邻重投影）× 研究区面内。无重叠、投影未知或没有
共同有效像元时拒绝，不产出看似可用的空结果。
"""

from __future__ import annotations

import json
import math
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from remote_image.core.contracts import (
    GridSpec, PreparedInputs, RasterAsset, ResamplingName, StudyArea,
)
from remote_image.core.validation import ContractValidationError
from remote_image.modules.data import ortho as _ortho

ALLOWED_RESAMPLING = {"nearest", "bilinear", "cubic", "average", "mode"}


class DataPreparationError(ContractValidationError):
    """数据准备失败；``code`` 沿用契约错误码。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


def _require_gis():
    gis = _ortho._require_gis()
    from rasterio.features import geometry_mask
    gis["geometry_mask"] = geometry_mask
    return gis


def _validated_grid(grid: GridSpec):
    gis = _require_gis()
    values = tuple(float(value) for value in grid.transform)
    if len(values) != 6 or not all(math.isfinite(value) for value in values):
        raise DataPreparationError("GRID_MISMATCH", "GridSpec.transform 必须是 6 个有限仿射系数")
    if not isinstance(grid.width, int) or not isinstance(grid.height, int) or grid.width <= 0 or grid.height <= 0:
        raise DataPreparationError("GRID_MISMATCH", "GridSpec 宽高必须是正整数")
    for label, value in (("pixel_size_x_m", grid.pixel_size_x_m), ("pixel_size_y_m", grid.pixel_size_y_m)):
        if not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise DataPreparationError("GRID_MISMATCH", f"GridSpec.{label} 必须为正数")
    transform = gis["rasterio"].Affine(*values)
    if transform.b != 0 or transform.d != 0:
        raise DataPreparationError("GRID_MISMATCH", "本版只支持北向上的矩形网格")
    if abs(abs(transform.a) - grid.pixel_size_x_m) > max(1e-9, grid.pixel_size_x_m * 1e-6):
        raise DataPreparationError("GRID_MISMATCH", "pixel_size_x_m 与 transform.a 不一致")
    if abs(abs(transform.e) - grid.pixel_size_y_m) > max(1e-9, grid.pixel_size_y_m * 1e-6):
        raise DataPreparationError("GRID_MISMATCH", "pixel_size_y_m 与 transform.e 不一致")
    return transform


def _target_crs(target_crs: str):
    gis = _require_gis()
    try:
        crs = gis["CRS"].from_user_input(target_crs)
    except Exception as exc:
        raise DataPreparationError("CRS_MISMATCH", f"无法解析目标 CRS：{target_crs}（{exc}）") from exc
    if not crs.is_projected:
        raise DataPreparationError("INPUT_INVALID", f"目标 CRS 必须是当地米制投影（当前 {target_crs}）")
    return crs


def _warp_to_grid(asset: RasterAsset, path: Path, grid: GridSpec, transform, target_crs: str, gis):
    """把一幅栅格投到目标网格；返回 (有效像元布尔数组, 输出波段数, dtype, nodata)。"""
    np = gis["np"]
    rasterio = gis["rasterio"]
    source_file = Path(asset.path)
    if not source_file.is_file():
        raise DataPreparationError("INPUT_MISSING", f"影像资产 {asset.asset_id} 不存在：{source_file.as_posix()}")
    with rasterio.open(source_file) as dataset:
        if dataset.crs is None:
            raise DataPreparationError(
                "CRS_MISMATCH", f"影像没有投影信息，拒绝配准：{source_file.as_posix()}",
            )
        grid_bounds = tuple(float(value) for value in rasterio.windows.bounds(
            gis["Window"](0, 0, grid.width, grid.height), transform,
        ))
        grid_in_source = gis["transform_bounds"](target_crs, dataset.crs, *grid_bounds, densify_pts=21)
        window = gis["from_bounds"](*grid_in_source, transform=dataset.transform)
        window = window.round_offsets().round_lengths().intersection(
            gis["Window"](0, 0, dataset.width, dataset.height)
        )
        if window.width <= 0 or window.height <= 0:
            raise DataPreparationError(
                "INPUT_INVALID", f"影像 {asset.asset_id} 与目标网格没有重叠，无法配准",
            )
        data = dataset.read(window=window)
        source_mask = dataset.dataset_mask(window=window)
        source_transform = dataset.window_transform(window)
        source_nodata = dataset.nodata
        source_crs = dataset.crs
        dtype = dataset.dtypes[0]
        descriptions = dataset.descriptions
        if any(dataset.dtypes[index] != dtype for index in range(dataset.count)):
            dtype = "float64"  # 波段类型不一致时提升，避免静默截断

    fill = source_nodata if source_nodata is not None else 0
    destination = np.full((data.shape[0], grid.height, grid.width), fill, dtype=dtype)
    resampling = getattr(gis["Resampling"], gis["resampling_name"])
    for index in range(data.shape[0]):
        gis["reproject"](
            source=data[index].astype(dtype),
            destination=destination[index],
            src_transform=source_transform,
            src_crs=source_crs,
            src_nodata=source_nodata,
            dst_transform=transform,
            dst_crs=target_crs,
            dst_nodata=source_nodata,
            resampling=resampling,
        )
    valid = np.zeros((grid.height, grid.width), dtype="uint8")
    gis["reproject"](
        source=(source_mask > 0).astype("uint8"),
        destination=valid,
        src_transform=source_transform,
        src_crs=source_crs,
        src_nodata=None,
        dst_transform=transform,
        dst_crs=target_crs,
        resampling=gis["Resampling"].nearest,
    )
    valid_mask = valid > 0
    if source_nodata is not None:
        valid_mask &= np.all(destination != source_nodata, axis=0)

    profile: dict[str, Any] = {
        "driver": "GTiff", "height": grid.height, "width": grid.width,
        "count": destination.shape[0], "dtype": str(destination.dtype),
        "crs": target_crs, "transform": transform, "nodata": source_nodata,
        "compress": "deflate",
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(path, "w", **profile) as output:
        output.write(destination)
        output.write_mask(valid_mask.astype("uint8") * 255)
        for index in range(destination.shape[0]):
            if descriptions and descriptions[index]:
                output.set_band_description(index + 1, descriptions[index])
            elif index < len(asset.bands):
                output.set_band_description(index + 1, asset.bands[index])
        output.update_tags(
            prepare_pair="stage4-r1", target_crs=target_crs,
            source_asset_id=asset.asset_id, resampling=gis["resampling_name"],
        )
    return valid_mask, destination.shape[0], str(destination.dtype), source_nodata


def prepare_pair(
    pre: RasterAsset,
    post: RasterAsset,
    area: StudyArea,
    target_crs: str,
    grid: GridSpec,
    resampling: ResamplingName,
    output_dir: Path,
) -> PreparedInputs:
    """两期影像 → 同一 CRS/transform/宽高 + 联合有效掩膜（研究区面内）。"""
    gis = _require_gis()
    np = gis["np"]
    if resampling not in ALLOWED_RESAMPLING:
        raise DataPreparationError("INPUT_INVALID", f"不支持的 resampling：{resampling}")
    gis["resampling_name"] = resampling
    crs = _target_crs(target_crs)
    transform = _validated_grid(grid)
    try:
        area_geometry = _ortho._read_area_geometry(area)
    except _ortho.OrthoRegistrationError as exc:
        raise DataPreparationError(exc.code, exc.args[0]) from exc
    area_in_target = _ortho._reproject_geometry(
        area_geometry,
        gis["Transformer"].from_crs(area.coordinate_reference_system, target_crs, always_xy=True),
    )

    grid_polygon = _ortho._bounds_polygon(tuple(gis["rasterio"].windows.bounds(
        gis["Window"](0, 0, grid.width, grid.height), transform,
    )))
    if not area_in_target.intersects(grid_polygon) or area_in_target.intersection(grid_polygon).area <= 0:
        raise DataPreparationError("INPUT_INVALID", "研究区与目标网格没有重叠，无法配准")
    for asset in (pre, post):
        if not Path(asset.path).is_file():
            raise DataPreparationError("INPUT_MISSING", f"影像资产 {asset.asset_id} 不存在：{Path(asset.path).as_posix()}")

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    pre_path = output_dir / "pre_event.tif"
    post_path = output_dir / "post_event.tif"
    valid_path = output_dir / "valid_mask.tif"
    warnings: list[str] = []

    pre_valid, pre_bands, pre_dtype, _ = _warp_to_grid(pre, pre_path, grid, transform, crs.to_string(), gis)
    post_valid, post_bands, post_dtype, _ = _warp_to_grid(post, post_path, grid, transform, crs.to_string(), gis)
    if pre_bands != post_bands:
        raise DataPreparationError("INPUT_INVALID", f"两期波段数不一致：{pre_bands} vs {post_bands}")

    inside_area = gis["geometry_mask"](
        [area_in_target.__geo_interface__], out_shape=(grid.height, grid.width),
        transform=transform, invert=True, all_touched=False,
    )
    joint = pre_valid & post_valid & inside_area
    valid_count = int(joint.sum())
    if valid_count == 0:
        for path in (pre_path, post_path):
            path.unlink(missing_ok=True)
        raise DataPreparationError(
            "NO_VALID_PIXELS",
            "两期影像在目标网格与研究区内没有共同有效像元（NoData/掩膜/范围不交叠），拒绝交付",
        )

    rasterio = gis["rasterio"]
    with rasterio.open(valid_path, "w", driver="GTiff", width=grid.width, height=grid.height, count=1,
                       dtype="uint8", crs=crs.to_string(), transform=transform, nodata=0,
                       compress="deflate") as output:
        output.write(joint.astype("uint8"), 1)
        output.set_band_description(1, "joint_valid")

    if pre.coordinate_reference_system != post.coordinate_reference_system:
        warnings.append(
            f"两期源 CRS 不同（{pre.coordinate_reference_system} / {post.coordinate_reference_system}），已统一到 {target_crs}"
        )
    if pre.acquired_at and post.acquired_at and post.acquired_at < pre.acquired_at:
        warnings.append("灾后影像采集时间早于灾前影像，时相顺序需由调用方确认")
    if pre.bands != post.bands:
        warnings.append(f"两期波段命名不同：{pre.bands} / {post.bands}；输出保留各自描述")

    def derived(asset: RasterAsset, path: Path, role: str) -> RasterAsset:
        note = f"prepare_pair 输出（{role}）：{target_crs}，{resampling}，见 preparation.json"
        return replace(
            asset, asset_id=f"{asset.asset_id}_prepared", path=path,
            coordinate_reference_system=crs.to_string(),
            pixel_size_m=max(float(grid.pixel_size_x_m), float(grid.pixel_size_y_m)),
            footprint=None,
            quality_notes=f"{asset.quality_notes.strip()}；{note}" if asset.quality_notes else note,
        )

    pre_out = derived(pre, pre_path, "pre_event")
    post_out = derived(post, post_path, "post_event")
    for asset in (pre_out, post_out):
        try:
            from remote_image.core.validation import validate_contract

            validate_contract(asset)
        except ContractValidationError as exc:  # pragma: no cover - 防御
            raise DataPreparationError("PROCESSING_FAILED", f"派生资产不符合 RasterAsset 契约：{exc}") from exc

    total = int(grid.width * grid.height)
    report = {
        "schema_version": "2.0",
        "report_type": "r1_prepare_pair",
        "study_area_id": area.identifier,
        "target_crs": crs.to_string(),
        "resampling": resampling,
        "grid": {
            "transform": [float(value) for value in grid.transform],
            "width": grid.width, "height": grid.height,
            "pixel_size_x_m": float(grid.pixel_size_x_m), "pixel_size_y_m": float(grid.pixel_size_y_m),
        },
        "input_asset_ids": [pre.asset_id, post.asset_id],
        "output_assets": {"pre_event": pre_out.asset_id, "post_event": post_out.asset_id},
        "artifacts": {"pre_event": "pre_event.tif", "post_event": "post_event.tif", "valid_mask": "valid_mask.tif"},
        "metrics": {
            "total_pixels": total,
            "valid_pixels": valid_count,
            "valid_fraction": round(valid_count / total, 6),
            "pre_valid_pixels": int(pre_valid.sum()),
            "post_valid_pixels": int(post_valid.sum()),
            "area_pixels": int(inside_area.sum()),
            "bands": pre_bands,
            "pre_dtype": pre_dtype,
            "post_dtype": post_dtype,
        },
        "warnings": warnings,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "tool": {"name": "remote_image.modules.data.preparation.prepare_pair", "version": "1.0"},
    }
    (output_dir / "preparation.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    return PreparedInputs(
        pre_event=pre_out,
        post_event=post_out,
        study_area_id=area.identifier,
        grid=grid,
        valid_mask=valid_path,
    )
