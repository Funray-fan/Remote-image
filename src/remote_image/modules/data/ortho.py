"""R1 阶段三：无人机正射成果登记与按研究区裁切。

职责边界（协作契约 v1.6 / 机器契约 2.0）：

- 本模块只处理**已有的**正射 GeoTIFF：登记来源、许可、校验值、时间、
  CRS 与 source_type，并按研究区裁切到目标 CRS，产出带地理参考的标准
  ``RasterAsset``、有效范围和质检报告。
- 不运行摄影测量，不判断正射是否满足核查精度；正射生成与质量结论由 R3
  的 ``build_orthomosaic``/``check_orthomosaic`` 负责，本模块只拒绝无法登记
  或无法定位的输入。
- 复用公共登记签名 ``register_asset``/``update_asset_status``，不另造登记
  函数；裁切结果用新 asset_id 与独立输出路径，绝不覆盖输入文件。

产物约定见 ``docs/data/R1_STAGE3_ORTHO.md``。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from remote_image.core.contracts import (
    AssetRecord, AssetStatus, CheckItem, RasterAsset,
    RasterValidationReport, ResamplingName, ResultMeta, StudyArea, utc_now,
)
from remote_image.core.serialization import to_payload
from remote_image.core.validation import ContractValidationError, validate_contract, validate_payload

CATALOG_SCHEMA_VERSION = "2.0"
CLIP_METHOD = "ortho_clip_to_area"
CLIP_METHOD_VERSION = "1.0"

# 有效范围矢量化上限：超过该像素数时退回范围外包框，避免在大正射上做全图 union。
_MAX_VECTORIZE_PIXELS = 25_000_000

_STATUS_ORDER: dict[str, int] = {"planned": 0, "verified": 1, "acquired": 2, "usable": 3}


class OrthoRegistrationError(ContractValidationError):
    """R1 正射登记/裁切失败；``code`` 使用契约 v1.6 的错误码。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


def _require_gis():
    try:
        import geopandas as gpd
        import numpy as np
        import rasterio
        from pyproj import CRS, Transformer
        from rasterio.enums import Resampling
        from rasterio.features import shapes
        from rasterio.warp import calculate_default_transform, reproject, transform_bounds
        from rasterio.windows import Window, from_bounds
        from shapely.geometry import mapping, shape
        from shapely.ops import unary_union
        from shapely import transform as _shapely_transform_coords
    except ImportError as exc:  # pragma: no cover - 环境缺失时给出可执行提示
        raise OrthoRegistrationError(
            "INPUT_INVALID",
            "正射登记/裁切需要 rasterio、pyproj、numpy、geopandas 和 shapely，"
            "请执行：python -m pip install -e \".[gis]\"",
        ) from exc
    return {
        "gpd": gpd, "np": np, "rasterio": rasterio, "CRS": CRS,
        "Transformer": Transformer, "Resampling": Resampling, "shapes": shapes,
        "calculate_default_transform": calculate_default_transform,
        "reproject": reproject, "transform_bounds": transform_bounds,
        "Window": Window, "from_bounds": from_bounds, "mapping": mapping,
        "shape": shape, "transform_coords": _shapely_transform_coords,
        "unary_union": unary_union,
    }


def _reproject_geometry(geometry, transformer):
    """按 pyproj 变换重投影几何；shapely 2.x 的坐标级接口，兼容多部件几何。"""
    import numpy as np
    from shapely import transform as transform_coordinates

    def apply(coordinates):
        x, y = transformer.transform(coordinates[:, 0], coordinates[:, 1])
        return np.column_stack([x, y]).astype("float64")

    return transform_coordinates(geometry, apply)


# ---------------------------------------------------------------- 基础工具


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _ensure_file(path: Path, label: str) -> Path:
    candidate = Path(path)
    if not candidate.is_file():
        raise OrthoRegistrationError("INPUT_MISSING", f"{label}不存在：{candidate.as_posix()}")
    return candidate


def _read_area_geometry(area: StudyArea):
    gis = _require_gis()
    boundary = Path(area.boundary)
    _ensure_file(boundary, "研究区边界文件")
    frame = gis["gpd"].read_file(boundary)
    if frame.empty:
        raise OrthoRegistrationError("INPUT_INVALID", f"研究区边界没有要素：{boundary.as_posix()}")
    if frame.crs is None:
        raise OrthoRegistrationError(
            "CRS_MISMATCH",
            f"研究区文件缺少 CRS，无法与正射对齐：{boundary.as_posix()}",
        )
    declared = gis["CRS"].from_user_input(area.coordinate_reference_system)
    if not gis["CRS"].from_user_input(frame.crs).equals(declared):
        raise OrthoRegistrationError(
            "CRS_MISMATCH",
            f"StudyArea 声明 {area.coordinate_reference_system}，但文件为 {frame.crs}；"
            "请先统一研究区 CRS 再登记正射",
        )
    geometry = frame.geometry.union_all()
    if geometry.is_empty:
        raise OrthoRegistrationError("INPUT_INVALID", "研究区边界几何为空")
    if not geometry.is_valid:
        geometry = geometry.buffer(0)
        if geometry.is_empty:
            raise OrthoRegistrationError("INPUT_INVALID", "研究区边界几何无法修复")
    return geometry


def study_area_from_file(
    boundary: Path,
    identifier: str | None = None,
    coordinate_reference_system: str | None = None,
) -> StudyArea:
    """从 GeoJSON/GeoPackage 读取 CRS 生成 StudyArea，避免手填 CRS 出错。"""
    gis = _require_gis()
    path = _ensure_file(boundary, "研究区边界文件")
    frame = gis["gpd"].read_file(path, rows=1)
    if frame.crs is None:
        raise OrthoRegistrationError(
            "CRS_MISMATCH", f"研究区文件缺少 CRS：{path.as_posix()}",
        )
    crs = coordinate_reference_system or gis["CRS"].from_user_input(frame.crs).to_string()
    declared = gis["CRS"].from_user_input(crs)
    if not gis["CRS"].from_user_input(frame.crs).equals(declared):
        raise OrthoRegistrationError(
            "CRS_MISMATCH",
            f"指定的研究区 CRS {crs} 与文件 {frame.crs} 不一致",
        )
    return StudyArea(identifier or path.stem, path.as_posix(), declared.to_string())


# ---------------------------------------------------------------- 资产台账


def _empty_catalog() -> dict[str, Any]:
    return {"schema_version": CATALOG_SCHEMA_VERSION, "event_id": None, "updated_at": None, "assets": []}


def read_catalog(catalog: Path) -> dict[str, Any]:
    """读取登记台账；缺失视为空台账，版本不符直接拒绝，避免静默混用 v1。"""
    path = Path(catalog)
    if not path.exists():
        return _empty_catalog()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise OrthoRegistrationError("INPUT_INVALID", f"资产台账不是合法 JSON：{path.as_posix()}（{exc.msg}）") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("assets"), list):
        raise OrthoRegistrationError("INPUT_INVALID", f"资产台账缺少 assets 列表：{path.as_posix()}")
    if payload.get("schema_version") != CATALOG_SCHEMA_VERSION:
        raise OrthoRegistrationError(
            "INPUT_INVALID",
            f"资产台账 schema_version 为 {payload.get('schema_version')}，"
            f"本模块只写 {CATALOG_SCHEMA_VERSION}；请按迁移说明重建台账",
        )
    for index, entry in enumerate(payload["assets"]):
        if not isinstance(entry, dict) or "asset" not in entry or "record" not in entry:
            raise OrthoRegistrationError("INPUT_INVALID", f"资产台账第 {index} 条缺少 asset/record")
        validate_payload("RasterAsset", entry["asset"])
        validate_payload("AssetRecord", entry["record"])
    return payload


def _write_catalog(catalog: Path, payload: dict[str, Any]) -> None:
    path = Path(catalog)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload["updated_at"] = utc_now().isoformat()
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def register_asset(asset: RasterAsset, record: AssetRecord, catalog: Path) -> AssetRecord:
    """登记一幅栅格资产：补 sha256/spatial_coverage，写入或更新台账条目。

    ``asset`` 与 ``record`` 以 asset_id 关联；已下载文件必须留下 sha256。
    同一个 asset_id 再次登记是覆盖更新（用于重跑），不追加重复条目。
    """
    if asset.asset_id != record.asset_id:
        raise OrthoRegistrationError(
            "INPUT_INVALID",
            f"asset_id 不一致：RasterAsset={asset.asset_id}，AssetRecord={record.asset_id}",
        )
    is_raster_asset = isinstance(asset, RasterAsset)
    if not is_raster_asset:
        raise OrthoRegistrationError("INPUT_INVALID", "register_asset 只接受 RasterAsset")

    prepared = record
    source_path = Path(asset.path)
    if prepared.sha256 is None:
        if not source_path.is_file():
            raise OrthoRegistrationError("INPUT_MISSING", f"资产文件不存在：{source_path.as_posix()}")
        prepared = replace(prepared, sha256=sha256_file(source_path))
    if not prepared.spatial_coverage.strip():
        coverage = asset.footprint if asset.footprint is not None else source_path
        prepared = replace(prepared, spatial_coverage=Path(coverage).as_posix())

    validate_contract(asset)
    validate_contract(prepared)

    payload = read_catalog(catalog)
    entry = {"asset": to_payload(asset), "record": to_payload(prepared)}
    replaced = False
    for index, existing in enumerate(payload["assets"]):
        if existing["asset"]["asset_id"] == asset.asset_id:
            payload["assets"][index] = entry
            replaced = True
            break
    if not replaced:
        payload["assets"].append(entry)
    _write_catalog(catalog, payload)
    return prepared


def update_asset_status(
    catalog: Path, asset_id: str, status: AssetStatus, note: str | None = None,
) -> AssetRecord:
    """更新台账中的资产状态；状态只能向前流转，说明写入 limitations。"""
    if status not in _STATUS_ORDER:
        raise OrthoRegistrationError("INPUT_INVALID", f"未知资产状态：{status}")
    payload = read_catalog(catalog)
    for entry in payload["assets"]:
        record = entry["record"]
        if record["asset_id"] != asset_id:
            continue
        current = record["status"]
        if _STATUS_ORDER[status] < _STATUS_ORDER[current]:
            raise OrthoRegistrationError(
                "INPUT_INVALID",
                f"资产 {asset_id} 状态不能从 {current} 回退到 {status}",
            )
        limitations = list(record.get("limitations") or ())
        if note:
            note = note.strip()
            if note and note not in limitations:
                limitations.append(note)
        payload_status = status
        updated = AssetRecord(
            asset_id=record["asset_id"],
            source_url=record["source_url"],
            retrieved_at=_parse_time(record["retrieved_at"]),
            license_id=record["license_id"],
            sha256=record["sha256"],
            spatial_coverage=record["spatial_coverage"],
            time_range=(
                _parse_time(record["time_range"][0]),
                _parse_time(record["time_range"][1]),
            ),
            status=payload_status,
            limitations=tuple(limitations),
        )
        validate_contract(updated)
        entry["record"] = to_payload(updated)
        _write_catalog(catalog, payload)
        return updated
    raise OrthoRegistrationError("INPUT_MISSING", f"资产台账中没有 asset_id={asset_id}")


def _parse_time(value: str | None) -> datetime | None:
    if value is None:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


# ---------------------------------------------------------------- 正射登记


def raster_asset_from_file(
    path: Path,
    asset_id: str,
    source: str,
    *,
    acquired_at: datetime | None = None,
    source_type: Literal["satellite", "uav_orthomosaic", "public_orthomosaic"] = "uav_orthomosaic",
    is_substitute: bool = False,
    quality_notes: str | None = None,
    bands: tuple[str, ...] = (),
    footprint: Path | None = None,
) -> RasterAsset:
    """读取正射元数据生成 RasterAsset；缺 CRS 直接拒绝，不猜投影。"""
    gis = _require_gis()
    rasterio = gis["rasterio"]
    file_path = _ensure_file(path, "正射影像")
    with rasterio.open(file_path) as dataset:
        if dataset.crs is None:
            raise OrthoRegistrationError(
                "CRS_MISMATCH",
                f"正射缺少 CRS，不能登记为可定位资产：{file_path.as_posix()}",
            )
        if dataset.transform.b != 0 or dataset.transform.d != 0:
            raise OrthoRegistrationError(
                "INPUT_INVALID",
                "正射存在旋转/倾斜仿射，本版裁切只支持北向上网格",
            )
        pixel = abs(float(dataset.transform.a))
        band_names = tuple(bands) if bands else tuple(
            description or f"band_{index}"
            for index, description in enumerate(dataset.descriptions, start=1)
        )
        crs = dataset.crs.to_string()
    asset = RasterAsset(
        asset_id=asset_id,
        path=Path(file_path),
        acquired_at=acquired_at,
        source=source,
        coordinate_reference_system=crs,
        pixel_size_m=pixel,
        bands=band_names,
        footprint=Path(footprint) if footprint is not None else None,
        source_type=source_type,
        is_substitute=is_substitute,
        quality_notes=quality_notes,
    )
    validate_contract(asset)
    return asset


def _write_polygon_geojson(
    path: Path,
    geometry,
    source_crs: str,
    properties: dict[str, Any],
) -> Path:
    """RFC 7946：GeoJSON 一律写 EPSG:4326 经纬度，投影坐标留在 GeoTIFF/GPKG。"""
    gis = _require_gis()
    transformer = gis["Transformer"].from_crs(source_crs, "EPSG:4326", always_xy=True)
    lonlat = _reproject_geometry(geometry, transformer)
    path = Path(path)
    feature = {
        "type": "Feature",
        "properties": properties,
        "geometry": gis["mapping"](lonlat),
    }
    payload = {
        "type": "FeatureCollection",
        "name": path.stem,
        "features": [feature],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _bounds_polygon(bounds: tuple[float, float, float, float]):
    from shapely.geometry import box

    return box(*bounds)


def _grid_for_area(
    *,
    area_bounds: tuple[float, float, float, float],
    source_transform,
    source_crs,
    target_crs: str,
    same_crs: bool,
    window_size: tuple[int, int],
    window_bounds: tuple[float, float, float, float],
    gis,
):
    """确定输出网格：同 CRS 时对齐源网格，换 CRS 时按源分辨率投影。"""
    left, bottom, right, top = area_bounds
    if same_crs:
        pixel_x = abs(float(source_transform.a))
        pixel_y = abs(float(source_transform.e))
        origin_x = float(source_transform.c)
        origin_y = float(source_transform.f)
        # 对齐到源网格；加 1e-9 误差容忍，避免 79.999999 被 floor 成 79 而多出一行。
        left = origin_x + math.floor((left - origin_x) / pixel_x + 1e-9) * pixel_x
        top = origin_y - math.floor((origin_y - top) / pixel_y + 1e-9) * pixel_y
    else:
        width, height = window_size
        candidate, _, _ = gis["calculate_default_transform"](
            source_crs, target_crs, width, height, *window_bounds,
        )
        pixel_x = abs(float(candidate.a))
        pixel_y = abs(float(candidate.e))
        if not (math.isfinite(pixel_x) and math.isfinite(pixel_y) and pixel_x > 0 and pixel_y > 0):
            raise OrthoRegistrationError("PROCESSING_FAILED", "无法从源正射推导目标网格分辨率")
    width = max(1, int(math.ceil((right - left) / pixel_x)))
    height = max(1, int(math.ceil((top - bottom) / pixel_y)))
    transform = gis["rasterio"].Affine(pixel_x, 0.0, left, 0.0, -pixel_y, top)
    return transform, width, height, pixel_x, pixel_y


def clip_to_area(
    asset: RasterAsset,
    area: StudyArea,
    target_crs: str,
    output_path: Path,
    resampling: ResamplingName,
) -> RasterAsset:
    """把正射裁到研究区并转到目标 CRS，返回新的 RasterAsset。

    - 输出永远是新文件；与输入同一路径时直接拒绝，不覆盖。
    - 保留 source_type、is_substitute、acquired_at、bands，并生成
      ``<stem>_footprint.geojson`` 与 ``<stem>_valid_extent.geojson``。
    - 目标 CRS 必须是投影坐标系，面积/距离需要米制单位。
    """
    gis = _require_gis()
    rasterio = gis["rasterio"]
    np = gis["np"]

    if resampling not in {"nearest", "bilinear", "cubic", "average", "mode"}:
        raise OrthoRegistrationError("INPUT_INVALID", f"不支持的重采样方法：{resampling}")

    source_path = _ensure_file(asset.path, "正射影像")
    destination = Path(output_path)
    if destination.suffix.lower() not in {".tif", ".tiff"}:
        raise OrthoRegistrationError("INPUT_INVALID", f"裁切输出必须是 GeoTIFF：{destination.as_posix()}")
    if destination.resolve() == source_path.resolve():
        raise OrthoRegistrationError(
            "INPUT_INVALID",
            "裁切不得覆盖输入正射；请使用独立的输出路径",
        )

    target = gis["CRS"].from_user_input(target_crs)
    if not target.is_projected:
        raise OrthoRegistrationError(
            "INPUT_INVALID",
            f"裁切目标 CRS 必须是投影坐标系（当前 {target_crs}）；"
            "经纬度只用于交换与展示",
        )

    area_geometry = _read_area_geometry(area)

    with rasterio.open(source_path) as dataset:
        if dataset.crs is None:
            raise OrthoRegistrationError(
                "CRS_MISMATCH", f"正射缺少 CRS：{source_path.as_posix()}",
            )
        if dataset.transform.b != 0 or dataset.transform.d != 0:
            raise OrthoRegistrationError("INPUT_INVALID", "正射存在旋转/倾斜仿射，本版不支持裁切")

        area_to_target = gis["Transformer"].from_crs(
            area.coordinate_reference_system, target_crs, always_xy=True,
        )
        area_in_target = _reproject_geometry(area_geometry, area_to_target)
        area_bounds = tuple(float(value) for value in area_in_target.bounds)

        source_bounds_in_target = gis["transform_bounds"](
            dataset.crs, target_crs, *dataset.bounds, densify_pts=21,
        )
        left = max(area_bounds[0], float(source_bounds_in_target[0]))
        bottom = max(area_bounds[1], float(source_bounds_in_target[1]))
        right = min(area_bounds[2], float(source_bounds_in_target[2]))
        top = min(area_bounds[3], float(source_bounds_in_target[3]))
        if right <= left or top <= bottom:
            raise OrthoRegistrationError(
                "INPUT_INVALID",
                "研究区与正射影像没有重叠，无法裁切；请检查事件、CRS 或影像配准",
            )
        clipped_bounds = (left, bottom, right, top)

        source_bounds = gis["transform_bounds"](
            target_crs, dataset.crs, *clipped_bounds, densify_pts=21,
        )
        window = gis["from_bounds"](*source_bounds, transform=dataset.transform)
        window = window.round_offsets().round_lengths()
        window = window.intersection(gis["Window"](0, 0, dataset.width, dataset.height))
        if window.width <= 0 or window.height <= 0:
            raise OrthoRegistrationError("INPUT_INVALID", "研究区窗口在源正射中为空")

        same_crs = gis["CRS"].from_user_input(dataset.crs).equals(target)
        transform, width, height, pixel_x, pixel_y = _grid_for_area(
            area_bounds=clipped_bounds,
            source_transform=dataset.transform,
            source_crs=dataset.crs,
            target_crs=target_crs,
            same_crs=same_crs,
            window_size=(int(window.width), int(window.height)),
            window_bounds=gis["transform_bounds"](
                dataset.crs, target_crs,
                *gis["rasterio"].windows.bounds(window, dataset.transform),
                densify_pts=21,
            ),
            gis=gis,
        )

        data = dataset.read(window=window)
        source_mask = dataset.dataset_mask(window=window)
        source_transform = dataset.window_transform(window)
        source_crs = dataset.crs
        nodata = dataset.nodata
        dtype = dataset.dtypes[0]
        descriptions = dataset.descriptions
        count = dataset.count

    destination.parent.mkdir(parents=True, exist_ok=True)
    profile: dict[str, Any] = {
        "driver": "GTiff",
        "height": height,
        "width": width,
        "count": count,
        "dtype": dtype,
        "crs": target_crs,
        "transform": transform,
        "nodata": nodata,
        "compress": "deflate",
        "BIGTIFF": "IF_SAFER",
    }
    if width >= 256 and height >= 256:
        profile.update({"tiled": True, "blockxsize": 256, "blockysize": 256})

    fill_value = nodata if nodata is not None else 0
    destination_data = np.full((count, height, width), fill_value, dtype=dtype)
    resampling_method = getattr(gis["Resampling"], resampling)

    with rasterio.open(destination, "w", **profile) as output:
        for index in range(count):
            gis["reproject"](
                source=data[index],
                destination=destination_data[index],
                src_transform=source_transform,
                src_crs=source_crs,
                src_nodata=nodata,
                dst_transform=transform,
                dst_crs=target_crs,
                dst_nodata=nodata,
                resampling=resampling_method,
            )
        valid = np.zeros((height, width), dtype="uint8")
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
        for index in range(count):
            output.write(destination_data[index], index + 1)
            if descriptions and descriptions[index]:
                output.set_band_description(index + 1, descriptions[index])
        output.write_mask((valid > 0).astype("uint8") * 255)
        output.update_tags(
            source_asset_id=asset.asset_id,
            clip_method=CLIP_METHOD,
            clip_method_version=CLIP_METHOD_VERSION,
            target_crs=target_crs,
            resampling=resampling,
            study_area_id=area.identifier,
        )

    if not bool(valid.any()):
        raise OrthoRegistrationError(
            "NO_VALID_PIXELS",
            "裁切结果没有有效像元；请检查正射有效范围、研究区与 NoData 设置",
        )

    footprint_path = destination.with_name(f"{destination.stem}_footprint.geojson")
    extent_path = destination.with_name(f"{destination.stem}_valid_extent.geojson")
    valid_geometry, vectorized = _valid_extent_geometry(valid, transform, gis)
    _write_polygon_geojson(
        footprint_path,
        _bounds_polygon((left, bottom, right, top)),
        target_crs,
        {"asset_id": asset.asset_id, "kind": "clip_bounds", "crs": target_crs},
    )
    _write_polygon_geojson(
        extent_path,
        valid_geometry,
        target_crs,
        {
            "asset_id": asset.asset_id,
            "kind": "valid_extent",
            "crs": target_crs,
            "vectorized": vectorized,
            "valid_fraction": round(float(valid.mean()), 6),
        },
    )

    note = f"按研究区 {area.identifier} 裁切至 {target_crs}（{resampling}）"
    notes = asset.quality_notes.strip() if asset.quality_notes else ""
    quality_notes = f"{notes}；{note}" if notes else note
    clipped = RasterAsset(
        asset_id=f"{asset.asset_id}_clip",
        path=destination,
        acquired_at=asset.acquired_at,
        source=asset.source,
        coordinate_reference_system=target.to_string(),
        pixel_size_m=pixel_x,
        bands=asset.bands,
        footprint=footprint_path,
        source_type=asset.source_type,
        is_substitute=asset.is_substitute,
        quality_notes=quality_notes,
    )
    if clipped.asset_id == asset.asset_id:  # pragma: no cover - 防御性检查
        raise OrthoRegistrationError("PROCESSING_FAILED", "裁切资产 ID 未变化")
    validate_contract(clipped)
    return clipped


def _valid_extent_geometry(valid_mask, transform, gis):
    """把有效像元掩膜转成多边形；大地物退回外包框并标注。"""
    np = gis["np"]
    height, width = valid_mask.shape
    if height * width > _MAX_VECTORIZE_PIXELS:
        rows, columns = np.nonzero(valid_mask)
        left, top = transform * (float(columns.min()), float(rows.min()))
        right, bottom = transform * (float(columns.max() + 1), float(rows.max() + 1))
        return _bounds_polygon((left, bottom, right, top)), False
    polygons = [
        gis["shape"](geometry)
        for geometry, value in gis["shapes"](
            valid_mask.astype("uint8"), mask=valid_mask > 0, transform=transform, connectivity=4,
        )
        if value == 1
    ]
    if not polygons:  # pragma: no cover - 调用方已保证有有效像元
        raise OrthoRegistrationError("NO_VALID_PIXELS", "有效范围无法矢量化")
    geometry = gis["unary_union"](polygons)
    return geometry.simplify(max(abs(transform.a), abs(transform.e)) * 0.5), True


# ---------------------------------------------------------------- 裁切后质检


def validate_clipped_ortho(
    source: RasterAsset,
    clipped: RasterAsset,
    area: StudyArea,
    target_crs: str,
    *,
    source_sha256: str,
    coverage_tolerance_px: float = 1.5,
) -> RasterValidationReport:
    """独立复读裁切产物，检查 CRS、覆盖、有效像元、波段与“未改写输入”。"""
    gis = _require_gis()
    rasterio = gis["rasterio"]
    np = gis["np"]

    checks: list[CheckItem] = []
    warnings: list[str] = []
    metrics: dict[str, Any] = {}
    artifacts: dict[str, Path] = {}

    def add(name: str, status: str, expected: Any, actual: Any, message: str) -> None:
        checks.append(CheckItem(name, status, expected, actual, message))  # type: ignore[arg-type]

    source_file = Path(source.path)
    clipped_file = Path(clipped.path)
    add(
        "input_unchanged",
        "pass" if source_file.is_file() and sha256_file(source_file) == source_sha256 else "fail",
        source_sha256,
        None if not source_file.is_file() else ("unchanged" if sha256_file(source_file) == source_sha256 else "modified"),
        "裁切后输入正射的 sha256 必须保持不变",
    )
    artifacts["ortho"] = clipped_file

    try:
        with rasterio.open(source_file) as source_dataset, rasterio.open(clipped_file) as dataset:
            source_crs = source_dataset.crs
            crs_text = dataset.crs.to_string() if dataset.crs else None
            target = gis["CRS"].from_user_input(target_crs)
            add(
                "crs", "pass" if dataset.crs is not None and gis["CRS"].from_user_input(dataset.crs).equals(target) else "fail",
                target_crs, crs_text, "裁切输出必须使用目标 CRS",
            )
            same_size = dataset.count == source_dataset.count
            add(
                "bands",
                "pass" if same_size else "fail",
                source_dataset.count,
                dataset.count,
                "裁切不得增删波段",
            )
            add(
                "dtype",
                "pass" if dataset.dtypes[0] == source_dataset.dtypes[0] else "warning",
                source_dataset.dtypes[0],
                dataset.dtypes[0],
                "裁切应保留原始像元类型",
            )

            pixel = abs(float(dataset.transform.a))
            add(
                "pixel_size",
                "pass" if clipped.pixel_size_m is not None and abs(pixel - clipped.pixel_size_m) <= max(1e-9, pixel * 1e-6) else "fail",
                clipped.pixel_size_m,
                pixel,
                "RasterAsset 的 pixel_size_m 必须与文件一致",
            )

            mask = dataset.dataset_mask()
            valid_pixels = int((mask > 0).sum())
            total_pixels = int(mask.size)
            valid_fraction = valid_pixels / total_pixels if total_pixels else 0.0
            metrics.update(
                {
                    "width": dataset.width,
                    "height": dataset.height,
                    "count": dataset.count,
                    "dtype": dataset.dtypes[0],
                    "crs": crs_text,
                    "pixel_size_m": pixel,
                    "valid_fraction": round(valid_fraction, 6),
                    "valid_pixels": valid_pixels,
                    "total_pixels": total_pixels,
                    "bytes": clipped_file.stat().st_size,
                    "sha256": sha256_file(clipped_file),
                },
            )
            add(
                "valid_pixels",
                "pass" if valid_pixels > 0 else "fail",
                ">0",
                valid_pixels,
                "裁切结果必须有有效像元",
            )
            if dataset.nodata is None and not dataset.mask_flag_enums[0]:
                warnings.append("裁切结果没有 NoData 也没有掩膜，下游需按有效范围矢量判断")
            if dataset.nodata is None:
                add(
                    "nodata",
                    "warning",
                    "declared nodata",
                    None,
                    "源正射未声明 NoData；已写入内部掩膜并以有效范围矢量交接",
                )

            area_geometry = _read_area_geometry(area)
            transformer = gis["Transformer"].from_crs(
                area.coordinate_reference_system, target_crs, always_xy=True,
            )
            area_target = _reproject_geometry(area_geometry, transformer)
            area_bounds = area_target.bounds
            clip_bounds = tuple(float(value) for value in dataset.bounds)
            tolerance = max(abs(dataset.transform.a), abs(dataset.transform.e)) * coverage_tolerance_px
            inside = (
                clip_bounds[0] >= area_bounds[0] - tolerance
                and clip_bounds[1] >= area_bounds[1] - tolerance
                and clip_bounds[2] <= area_bounds[2] + tolerance
                and clip_bounds[3] <= area_bounds[3] + tolerance
            )
            add(
                "inside_study_area",
                "pass" if inside else "fail",
                "输出范围位于研究区内",
                clip_bounds,
                "裁切结果不得超出研究区范围",
            )
            clipped_geometry = gis["shape"]({
                "type": "Polygon",
                "coordinates": [[
                    (clip_bounds[0], clip_bounds[1]), (clip_bounds[2], clip_bounds[1]),
                    (clip_bounds[2], clip_bounds[3]), (clip_bounds[0], clip_bounds[3]),
                    (clip_bounds[0], clip_bounds[1]),
                ]],
            })
            covered = area_target.intersection(clipped_geometry).area
            area_total = area_target.area
            coverage = covered / area_total if area_total > 0 else 0.0
            metrics["study_area_coverage"] = round(float(coverage), 6)
            if coverage < 0.999:
                warnings.append(
                    f"正射仅覆盖研究区 {coverage:.1%}；未覆盖部分不得解释为无灾情"
                )
                add(
                    "study_area_coverage", "warning", ">=0.999", round(float(coverage), 6),
                    "研究区未被正射完全覆盖，需在核查中标注缺口",
                )
            else:
                add("study_area_coverage", "pass", ">=0.999", round(float(coverage), 6), "研究区已被正射覆盖")

        for name, path in (
            ("footprint", clipped.footprint),
            ("valid_extent", clipped_file.with_name(f"{clipped_file.stem}_valid_extent.geojson")),
        ):
            if path is None:
                add(f"{name}_file", "fail", "present", None, f"缺少 {name} 矢量")
                continue
            exists = Path(path).is_file()
            add(
                f"{name}_file", "pass" if exists else "fail", "present",
                Path(path).as_posix(), f"{name} 必须存在",
            )
            if exists:
                artifacts[name] = Path(path)
    except OrthoRegistrationError:
        raise
    except Exception as exc:  # pragma: no cover - 文件损坏等
        add("readable", "fail", True, False, f"读取裁切结果失败：{exc}")

    status: Literal["pass", "warning", "fail"]
    if any(check.status == "fail" for check in checks):
        status = "fail"
    elif any(check.status == "warning" for check in checks) or warnings:
        status = "warning"
    else:
        status = "pass"
    return RasterValidationReport(
        status=status, checks=tuple(checks), metrics=metrics, warnings=tuple(warnings), artifacts=artifacts,
    )


# ---------------------------------------------------------------- 原片清点


def inventory_raw_photos(image_directory: Path) -> dict[str, Any]:
    """清点原始航片目录，供 R3 的 OrthomosaicRequest 使用；不拷贝原片。"""
    folder = Path(image_directory)
    if not folder.is_dir():
        raise OrthoRegistrationError("INPUT_MISSING", f"原始航片目录不存在：{folder.as_posix()}")
    image_suffixes = {".jpg", ".jpeg", ".tif", ".tiff", ".png"}
    files = sorted(path for path in folder.rglob("*") if path.is_file() and path.suffix.lower() in image_suffixes)
    total_bytes = sum(path.stat().st_size for path in files)
    gps_tagged: int | None = None
    camera_models: list[str] = []
    try:
        from PIL import Image, ExifTags
    except ImportError:  # pragma: no cover - Pillow 为可选依赖
        warnings = ["未安装 Pillow，无法统计 EXIF 定位；原始航片定位信息需人工核对"]
    else:
        gps_tag = next((key for key, name in ExifTags.TAGS.items() if name == "GPSInfo"), None)
        model_tag = next((key for key, name in ExifTags.TAGS.items() if name == "Model"), None)
        gps_tagged = 0
        for path in files:
            if path.suffix.lower() not in {".jpg", ".jpeg"}:
                continue
            try:
                with Image.open(path) as image:
                    exif = image.getexif()
                    if gps_tag is not None and gps_tag in exif:
                        gps_tagged += 1
                    model = exif.get(model_tag) if model_tag is not None else None
                    if isinstance(model, str) and model not in camera_models:
                        camera_models.append(model)
            except Exception:
                continue
        warnings = []
    if not files:
        warnings.append("原始航片目录没有可识别的影像文件")
    return {
        "image_directory": folder.as_posix(),
        "image_count": len(files),
        "total_bytes": total_bytes,
        "suffix_counts": {
            suffix: sum(1 for path in files if path.suffix.lower() == suffix)
            for suffix in sorted({path.suffix.lower() for path in files})
        },
        "gps_tagged_images": gps_tagged,
        "camera_models": camera_models,
        "warnings": warnings,
    }


# ---------------------------------------------------------------- 阶段三入口


@dataclass(frozen=True)
class Stage3OrthoBundle:
    """阶段三 R1 交接包：标准正射资产 + 台账 + 报告 + 元数据。"""

    event_id: str
    study_area_id: str
    source_asset: RasterAsset
    ortho_asset: RasterAsset
    catalog_path: Path
    report: RasterValidationReport
    artifacts: dict[str, Path]
    warnings: tuple[str, ...]


def register_stage3_ortho(
    *,
    event_id: str,
    ortho_path: Path,
    study_area: StudyArea,
    target_crs: str,
    output_dir: Path,
    source: str,
    license_id: str,
    source_type: Literal["satellite", "uav_orthomosaic", "public_orthomosaic"] = "uav_orthomosaic",
    is_substitute: bool = False,
    asset_id: str | None = None,
    acquired_at: datetime | None = None,
    retrieved_at: datetime | None = None,
    source_url: str | None = None,
    resampling: ResamplingName = "nearest",
    quality_notes: str | None = None,
    limitations: tuple[str, ...] = (),
    catalog_path: Path | None = None,
    raw_photo_dir: Path | None = None,
) -> Stage3OrthoBundle:
    """一次完成：登记源正射 → 裁切到研究区 → 质检 → 登记裁切资产 → 写交接件。"""
    if not event_id.strip():
        raise OrthoRegistrationError("INPUT_INVALID", "event_id 不能为空")
    if not license_id.strip():
        raise OrthoRegistrationError("INPUT_INVALID", "license_id 不能为空；许可未核实不得登记")
    delivered_dir = Path(output_dir)
    delivered_dir.mkdir(parents=True, exist_ok=True)

    source_file = _ensure_file(ortho_path, "正射影像")
    source_sha256 = sha256_file(source_file)
    catalog = Path(catalog_path) if catalog_path is not None else delivered_dir / "assets.json"
    if catalog.resolve() == source_file.resolve():
        raise OrthoRegistrationError("INPUT_INVALID", "资产台账不能指向正射影像本身")

    warnings: list[str] = []
    source_asset_id = asset_id or f"{event_id}_ortho_source"
    clip_asset_id = f"{source_asset_id}_clip"
    if clip_asset_id == source_asset_id:  # pragma: no cover - 构造保证
        raise OrthoRegistrationError("INPUT_INVALID", "源资产与裁切资产 ID 不能相同")

    source_footprint = delivered_dir / "ortho_source_footprint.geojson"
    with _require_gis()["rasterio"].open(source_file) as dataset:
        if dataset.crs is None:
            raise OrthoRegistrationError("CRS_MISMATCH", f"正射缺少 CRS：{source_file.as_posix()}")
        source_bounds = tuple(float(value) for value in dataset.bounds)
        source_crs = dataset.crs.to_string()
    _write_polygon_geojson(
        source_footprint, _bounds_polygon(source_bounds), source_crs,
        {"asset_id": source_asset_id, "kind": "source_bounds", "crs": source_crs},
    )

    source_asset = raster_asset_from_file(
        source_file,
        source_asset_id,
        source,
        acquired_at=acquired_at,
        source_type=source_type,
        is_substitute=is_substitute,
        quality_notes=quality_notes,
        footprint=source_footprint,
    )
    source_limitations = tuple(limitations)
    if is_substitute:
        source_limitations += ("替代/示例影像：只验证系统流程，不代表真实灾区精度",)
    if source_asset.pixel_size_m is None:
        warnings.append("源正射未提供像元尺寸，裁切结果的 pixel_size_m 由目标网格推导")

    source_record = register_asset(
        source_asset,
        AssetRecord(
            asset_id=source_asset.asset_id,
            source_url=source_url,
            retrieved_at=retrieved_at,
            license_id=license_id,
            sha256=source_sha256,
            spatial_coverage=source_footprint.as_posix(),
            time_range=(acquired_at, acquired_at),
            status="acquired",
            limitations=source_limitations,
        ),
        catalog,
    )

    ortho_path_out = delivered_dir / "ortho.tif"
    clipped = clip_to_area(source_asset, study_area, target_crs, ortho_path_out, resampling)
    if clipped.path.resolve() == source_file.resolve():  # pragma: no cover - clip_to_area 已拒绝
        raise OrthoRegistrationError("PROCESSING_FAILED", "裁切覆盖了输入文件")

    report = validate_clipped_ortho(
        source_asset, clipped, study_area, target_crs, source_sha256=source_sha256,
    )
    report_path = delivered_dir / "ortho_clip_report.json"
    validate_contract(report)
    report_path.write_text(
        json.dumps(to_payload(report), ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )

    warnings.extend(entry for entry in report.warnings if entry not in warnings)
    clipped_record = register_asset(
        clipped,
        AssetRecord(
            asset_id=clipped.asset_id,
            source_url=source_url,
            retrieved_at=retrieved_at,
            license_id=license_id,
            sha256=sha256_file(clipped.path),
            spatial_coverage=Path(clipped.footprint).as_posix() if clipped.footprint else "",
            time_range=(acquired_at, acquired_at),
            status="acquired",
            limitations=source_limitations + tuple(report.warnings),
        ),
        catalog,
    )
    if report.status != "fail":
        clipped_record = update_asset_status(
            catalog, clipped.asset_id, "usable",
            note=f"裁切与空间检查完成（{report.status}），见 ortho_clip_report.json",
        )
    else:
        warnings.append("裁切后质检未通过，资产状态保留 acquired")

    asset_payload_path = delivered_dir / "ortho_asset.json"
    asset_payload_path.write_text(
        json.dumps(to_payload(clipped), ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )

    # 原片清点先做，使 ResultMeta.warnings 能覆盖它的提示。
    inventory_artifact: Path | None = None
    if raw_photo_dir is not None:
        inventory = inventory_raw_photos(raw_photo_dir)
        inventory_artifact = delivered_dir / "uav_raw_inventory.json"
        inventory_artifact.write_text(
            json.dumps({"schema_version": "2.0", "event_id": event_id, **inventory},
                       ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        warnings.extend(item for item in inventory["warnings"] if item not in warnings)

    metadata_path = delivered_dir / "ortho_metadata.json"
    metadata = ResultMeta(
        schema_version="2.0",
        event_id=event_id,
        study_area_id=study_area.identifier,
        input_asset_ids=(source_asset.asset_id,),
        method=CLIP_METHOD,
        method_version=CLIP_METHOD_VERSION,
        parameters={
            "target_crs": target_crs,
            "resampling": resampling,
            "source_crs": source_asset.coordinate_reference_system,
            "source_asset_id": source_asset.asset_id,
            "output_asset_id": clipped.asset_id,
            "license_id": license_id,
            "source_type": source_type,
            "is_substitute": is_substitute,
            "study_area_boundary": study_area.boundary,
        },
        created_at=utc_now(),
        warnings=tuple(warnings),
    )
    validate_contract(metadata)
    metadata_path.write_text(
        json.dumps(to_payload(metadata), ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )

    artifacts: dict[str, Path] = {
        "ortho": clipped.path,
        "ortho_asset": asset_payload_path,
        "ortho_footprint": Path(clipped.footprint) if clipped.footprint else Path(),
        "ortho_valid_extent": clipped.path.with_name(f"{clipped.path.stem}_valid_extent.geojson"),
        "ortho_source_footprint": source_footprint,
        "ortho_clip_report": report_path,
        "ortho_metadata": metadata_path,
        "assets": catalog,
    }
    if inventory_artifact is not None:
        artifacts["uav_raw_inventory"] = inventory_artifact
    artifacts = {key: value for key, value in artifacts.items() if value and str(value)}

    return Stage3OrthoBundle(
        event_id=event_id,
        study_area_id=study_area.identifier,
        source_asset=source_asset,
        ortho_asset=clipped,
        catalog_path=catalog,
        report=report,
        artifacts=artifacts,
        warnings=tuple(warnings),
    )
