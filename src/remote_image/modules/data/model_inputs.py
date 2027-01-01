"""阶段四 R1-05：按 C2 的 ModelInputSpec 校验并准备光学模型输入。

* 只接受与 ``spec.sensors`` 一致的来源类型（如 ``satellite``），不靠文件名或后缀猜；
* 按 ``spec.bands`` 的顺序选带并重命名，缺带直接拒绝；
* 灾后光学影像的原生像元尺寸（换算为米）必须落在 ``spec`` 区间内；
* 输出以灾后栅格为基准：裁到研究区、灾前重投影到同一网格（bilinear，掩膜 nearest），
  写 ``pre_event.tif``、``post_event.tif``、``valid_mask.tif``、``tile_windows.json``
  与 ``preparation.json``；未做归一化，``spec.normalization`` 只记录，由模型适配器
  按清单约定执行（R1 不猜归一化参数）。
"""

from __future__ import annotations

import json
import math
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from remote_image.core.contracts import (
    GridSpec, ModelInputSpec, PreparedInputs, RasterAsset, StudyArea,
)
from remote_image.core.validation import ContractValidationError


class ModelInputError(ContractValidationError):
    """模型输入准备失败；``code`` 沿用契约错误码。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


def _require_rasterio():
    try:
        import numpy as np
        import rasterio
        from rasterio.features import geometry_mask
        from rasterio.mask import mask as mask_raster
        from rasterio.warp import Resampling, reproject
    except ImportError as exc:  # pragma: no cover
        raise ModelInputError(
            "INPUT_INVALID", "模型输入准备需要 rasterio/numpy，请安装项目的 GIS 依赖",
        ) from exc
    return np, rasterio, geometry_mask, mask_raster, Resampling, reproject


def _validate_spec(spec: ModelInputSpec, pre_event: RasterAsset | None) -> None:
    if not spec.bands or len(set(spec.bands)) != len(spec.bands) or any(not str(name).strip() for name in spec.bands):
        raise ModelInputError("INPUT_INVALID", "spec.bands 必须是非空且不重复的波段名")
    values = (spec.pixel_size_min_m, spec.pixel_size_max_m)
    if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in values) or not (0 < values[0] <= values[1]):
        raise ModelInputError("INPUT_INVALID", "spec 像元尺寸范围必须为正且 min<=max")
    if not isinstance(spec.tile_size_px, int) or spec.tile_size_px <= 0:
        raise ModelInputError("INPUT_INVALID", "spec.tile_size_px 必须为正整数")
    if not isinstance(spec.nodata_policy, str) or not spec.nodata_policy.strip():
        raise ModelInputError("INPUT_INVALID", "spec.nodata_policy 不能为空")
    if not isinstance(spec.normalization, dict) or not all(
        isinstance(value, (int, float)) and math.isfinite(value) for value in spec.normalization.values()
    ):
        raise ModelInputError("INPUT_INVALID", "spec.normalization 必须是数值字典")
    if pre_event is None:
        raise ModelInputError("INPUT_MISSING", "本版模型必需灾前影像（pre_event 不能为空）")


def _sensor_ok(asset: RasterAsset, spec: ModelInputSpec) -> bool:
    allowed = {str(sensor).strip().casefold() for sensor in spec.sensors if str(sensor).strip()}
    if not allowed:
        return True
    return asset.source_type.casefold() in allowed


def _load_area(path: Path, target_crs: str):
    """研究区面 → 目标 CRS 的 GeoJSON 几何列表（带文件 CRS 校验）。"""
    try:
        import geopandas as gpd
    except ImportError as exc:  # pragma: no cover
        raise ModelInputError("INPUT_INVALID", "读取研究区需要 geopandas") from exc
    from remote_image.modules.data import ortho as _ortho

    boundary = Path(path)
    if not boundary.is_file():
        raise ModelInputError("INPUT_MISSING", f"研究区边界文件不存在：{boundary.as_posix()}")
    frame = gpd.read_file(boundary)
    if frame.crs is None:
        raise ModelInputError("CRS_MISMATCH", f"研究区缺少 CRS：{boundary.as_posix()}")
    if frame.empty:
        raise ModelInputError("INPUT_INVALID", f"研究区边界没有要素：{boundary.as_posix()}")
    geometry = frame.geometry.union_all()
    if geometry.is_empty:
        raise ModelInputError("INPUT_INVALID", "研究区边界几何为空")
    from pyproj import Transformer

    transformer = Transformer.from_crs(frame.crs, target_crs, always_xy=True)
    projected = _ortho._reproject_geometry(geometry, transformer)
    return [projected.__geo_interface__]


def _selected_indexes(dataset, asset: RasterAsset, requested: tuple[str, ...]) -> list[int]:
    names = list(asset.bands) or [name for name in dataset.descriptions if name]
    if len(names) < dataset.count or any(not name for name in names):
        raise ModelInputError("INPUT_INVALID", f"栅格波段名缺失：{asset.path}")
    missing = [band for band in requested if band not in names]
    if missing:
        raise ModelInputError(
            "INPUT_INVALID", f"资产 {asset.asset_id} 缺少模型所需波段：{', '.join(missing)}",
        )
    indexes = [names.index(band) + 1 for band in requested]
    if max(indexes) > dataset.count:
        raise ModelInputError("INPUT_INVALID", f"波段元数据超出栅格波段数：{asset.path}")
    return indexes


def prepare_model_inputs(
    pre_event: RasterAsset | None,
    post_event: RasterAsset,
    area: StudyArea,
    spec: ModelInputSpec,
    output_dir: Path,
) -> PreparedInputs:
    """校验并准备光学模型输入（两期同网格 + 联合有效掩膜 + tile 索引）。"""
    np, rasterio, geometry_mask, mask_raster, Resampling, reproject = _require_rasterio()
    if not isinstance(spec, ModelInputSpec):
        raise ModelInputError("INPUT_INVALID", "spec 必须是 ModelInputSpec")
    _validate_spec(spec, pre_event)
    for asset in (pre_event, post_event):
        if not Path(asset.path).is_file():
            raise ModelInputError("INPUT_MISSING", f"影像文件不存在：{Path(asset.path).as_posix()}")
        if not _sensor_ok(asset, spec):
            raise ModelInputError(
                "INPUT_INVALID",
                f"资产 {asset.asset_id} 来源类型 {asset.source_type} 不在模型输入规格 sensors={list(spec.sensors)} 中，"
                "禁止准备自动推理输入",
            )
    if pre_event.acquired_at and post_event.acquired_at and post_event.acquired_at < pre_event.acquired_at:
        raise ModelInputError("INPUT_INVALID", "灾后影像采集时间早于灾前影像，时相顺序不满足模型输入要求")

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    post_path = output_dir / "post_event.tif"
    pre_path = output_dir / "pre_event.tif"
    valid_path = output_dir / "valid_mask.tif"
    metadata_path = output_dir / "preparation.json"
    tiles_path = output_dir / "tile_windows.json"
    warnings: list[str] = []

    with rasterio.open(post_event.path) as post_src:
        if post_src.crs is None:
            raise ModelInputError("CRS_MISMATCH", f"灾后影像没有投影信息：{post_event.path}")
        target = post_src.crs
        if not target.is_projected:
            raise ModelInputError("INPUT_INVALID", "模型输入网格必须是米制投影坐标系")
        unit_factor = float(target.linear_units_factor[1])
        indexes = _selected_indexes(post_src, post_event, spec.bands)
        geometries = _load_area(Path(area.boundary), target.to_string())
        try:
            cropped, post_transform = mask_raster(post_src, geometries, indexes=indexes, crop=True, filled=False)
        except ValueError as exc:
            raise ModelInputError("INPUT_INVALID", f"研究区与灾后影像没有交集，无法裁切：{exc}") from exc
        post_valid = ~np.any(np.ma.getmaskarray(cropped), axis=0)
        nodata = post_src.nodata
        post_data = cropped.filled(nodata if nodata is not None else 0)
        xres = math.hypot(post_transform.a, post_transform.d)
        yres = math.hypot(post_transform.b, post_transform.e)
        px_x_m, px_y_m = xres * unit_factor, yres * unit_factor
        if not (spec.pixel_size_min_m <= px_x_m <= spec.pixel_size_max_m and spec.pixel_size_min_m <= px_y_m <= spec.pixel_size_max_m):
            raise ModelInputError(
                "INPUT_INVALID",
                f"灾后影像像元尺寸 ({px_x_m:g}, {px_y_m:g}) m 超出模型输入规格 "
                f"[{spec.pixel_size_min_m:g}, {spec.pixel_size_max_m:g}] m",
            )
        if post_data.shape[1] == 0 or post_data.shape[2] == 0:
            raise ModelInputError("INPUT_INVALID", "裁切后的模型输入为空")
        profile = post_src.profile.copy()
        profile.update(driver="GTiff", count=len(indexes), width=post_data.shape[2], height=post_data.shape[1],
                       transform=post_transform, compress="deflate")
        if profile.get("tiled"):
            for key in ("blockxsize", "blockysize"):
                if int(profile.get(key, 0)) % 16 != 0:
                    profile.pop(key, None)
        else:
            profile.pop("blockxsize", None)
            profile.pop("blockysize", None)
        with rasterio.open(post_path, "w", **profile) as out:
            out.write(post_data)
            out.write_mask(post_valid.astype("uint8") * 255)
            for band_no, name in enumerate(spec.bands, 1):
                out.set_band_description(band_no, name)

    grid = GridSpec(
        transform=tuple(float(value) for value in post_transform)[:6],
        width=int(post_data.shape[2]), height=int(post_data.shape[1]),
        pixel_size_x_m=px_x_m, pixel_size_y_m=px_y_m,
    )
    post_valid = post_valid & geometry_mask(geometries, out_shape=(grid.height, grid.width), transform=post_transform, invert=True)

    with rasterio.open(pre_event.path) as pre_src:
        if pre_src.crs is None:
            raise ModelInputError("CRS_MISMATCH", f"灾前影像没有投影信息：{pre_event.path}")
        pre_indexes = _selected_indexes(pre_src, pre_event, spec.bands)
        pre_nodata = pre_src.nodata
        pre_dtype = pre_src.dtypes[pre_indexes[0] - 1]
        if any(pre_src.dtypes[index - 1] != pre_dtype for index in pre_indexes):
            pre_dtype = "float64"
        destination = np.full((len(pre_indexes), grid.height, grid.width),
                              pre_nodata if pre_nodata is not None else 0, dtype=pre_dtype)
        for out_index, source_index in enumerate(pre_indexes):
            reproject(
                source=rasterio.band(pre_src, source_index), destination=destination[out_index],
                src_transform=pre_src.transform, src_crs=pre_src.crs, src_nodata=pre_nodata,
                dst_transform=post_transform, dst_crs=target.to_string(), dst_nodata=pre_nodata,
                resampling=Resampling.bilinear,
            )
        source_coverage = np.all(pre_src.read_masks(pre_indexes) > 0, axis=0).astype("uint8") * 255
        destination_coverage = np.zeros((grid.height, grid.width), dtype="uint8")
        reproject(
            source=source_coverage, destination=destination_coverage,
            src_transform=pre_src.transform, src_crs=pre_src.crs,
            dst_transform=post_transform, dst_crs=target.to_string(), resampling=Resampling.nearest,
        )
        pre_profile = profile.copy()
        pre_profile.update(count=len(pre_indexes), width=grid.width, height=grid.height,
                           dtype=str(destination.dtype), nodata=pre_nodata)
        with rasterio.open(pre_path, "w", **pre_profile) as out:
            out.write(destination)
            out.write_mask(destination_coverage)
            for band_no, name in enumerate(spec.bands, 1):
                out.set_band_description(band_no, name)
        pre_valid = geometry_mask(geometries, out_shape=(grid.height, grid.width), transform=post_transform, invert=True)
        pre_valid = pre_valid & (destination_coverage > 0)
        if pre_nodata is not None:
            pre_valid = pre_valid & np.all(destination != pre_nodata, axis=0)

    valid = post_valid & pre_valid
    if not bool(valid.any()):
        for path in (pre_path, post_path):
            path.unlink(missing_ok=True)
        raise ModelInputError("NO_VALID_PIXELS", "按研究区与两期掩膜取交集后没有共同有效像元，拒绝交付")
    with rasterio.open(valid_path, "w", driver="GTiff", width=grid.width, height=grid.height, count=1,
                       dtype="uint8", crs=target.to_string(), transform=post_transform, nodata=0,
                       compress="deflate") as out:
        out.write(valid.astype("uint8"), 1)
        out.set_band_description(1, "joint_valid_pre_post_modelspec")

    tiles = []
    for row in range(0, grid.height, spec.tile_size_px):
        for col in range(0, grid.width, spec.tile_size_px):
            height = min(spec.tile_size_px, grid.height - row)
            width = min(spec.tile_size_px, grid.width - col)
            tiles.append({
                "tile_id": f"r{row:06d}_c{col:06d}", "row": row, "col": col,
                "height": height, "width": width,
                "bounds": list(rasterio.windows.bounds(rasterio.windows.Window(col, row, width, height), post_transform)),
            })
    tiles_path.write_text(json.dumps({"schema_version": "2.0", "tiles": tiles}, indent=2), encoding="utf-8")

    metadata = {
        "schema_version": "2.0",
        "report_type": "r1_prepare_model_inputs",
        "event_id": None,
        "study_area_id": area.identifier,
        "input_asset_ids": [asset.asset_id for asset in (pre_event, post_event) if asset],
        "target_crs": target.to_string(),
        "grid": {"transform": list(grid.transform), "width": grid.width, "height": grid.height,
                 "pixel_size_x_m": px_x_m, "pixel_size_y_m": px_y_m},
        "bands": list(spec.bands),
        "sensors": list(spec.sensors),
        "acquired_at": {
            "pre_event": pre_event.acquired_at.isoformat() if pre_event.acquired_at else None,
            "post_event": post_event.acquired_at.isoformat() if post_event.acquired_at else None,
        },
        "resampling": {"post_event": "native grid (mask clip)", "pre_event": "bilinear", "valid_mask": "nearest (pre cover) + exact polygon mask"},
        "nodata_policy": spec.nodata_policy,
        "normalization": dict(spec.normalization),
        "normalization_applied": False,
        "normalization_note": "R1 只记录 spec.normalization，不猜归一化；由 C2 适配器按清单约定应用",
        "valid_pixel_count": int(valid.sum()),
        "total_pixel_count": int(valid.size),
        "valid_fraction": round(float(valid.mean()), 6),
        "tile_size_px": spec.tile_size_px,
        "tile_count": len(tiles),
        "prepared_at": datetime.now(timezone.utc).isoformat(),
        "warnings": warnings,
        "limitations": ["normalization values are recorded but left to the model adapter"],
    }
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def output_asset(source: RasterAsset, path: Path) -> RasterAsset:
        return RasterAsset(
            asset_id=f"{source.asset_id}_prepared", path=path, acquired_at=source.acquired_at,
            source=source.source, coordinate_reference_system=target.to_string(),
            pixel_size_m=px_x_m, bands=tuple(spec.bands), footprint=None,
            source_type=source.source_type, is_substitute=source.is_substitute,
            quality_notes=f"Prepared with ModelInputSpec v2.0; see preparation.json",
        )

    return PreparedInputs(
        pre_event=output_asset(pre_event, pre_path),
        post_event=output_asset(post_event, post_path),
        study_area_id=area.identifier,
        grid=grid,
        valid_mask=valid_path,
    )
