"""阶段四 R1：原始航片清点、平铺去重、航测清单与重建输入数核对。

对应任务书 v1.1 的 R1-01 与 R1 工作内容第 2 条：

- 递归清点原片，逐文件记录可读性、sha256、EXIF 相机/采集时间/GPS 标签；
- 识别重复文件（按内容 sha256）与缺失项（无相机、无采集时间、无 GPS）；
- 生成**平铺且无重名**的 ``raw_photos/``、``flight.csv``，可选复制
  ``gcp_list.txt`` 与独立检查点 ``checkpoints.csv``；
- 核对 R3 重建入口（只读目录顶层影像文件）实际能看到的照片数，与清单
  ``included=true`` 的行数一致。

本模块不运行摄影测量；控制点参与解算，检查点只用于独立复核，二者不得互相替代。
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from remote_image.core.validation import ContractValidationError

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}
POSITIONING_SOURCES = {"GNSS", "RTK", "PPK", "unknown"}

FLIGHT_CSV_COLUMNS = (
    "event_id", "study_area_id", "flight_id", "filename", "sha256", "captured_at",
    "camera", "positioning_source", "gps_present", "source", "license_id",
    "display_allowed", "included", "exclusion_reason",
)
CHECKPOINT_COLUMNS = ("reference_x", "reference_y", "measured_x", "measured_y")


class PhotoPackageError(ContractValidationError):
    """航片清点/打包失败；``code`` 沿用契约错误码。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _parse_exif_datetime(raw: str | None, offset: str | None) -> str | None:
    """EXIF 时间本身不带时区；只有带 OffsetTime 时才输出带时区 ISO 8601。"""
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip().rstrip("\x00").strip()
    if not offset:
        return None
    try:
        parsed = datetime.strptime(text, "%Y:%m:%d %H:%M:%S")
        sign = 1 if offset.strip().startswith("+") else -1
        hours, minutes = offset.strip()[1:].split(":")
        from datetime import timedelta

        zone = timezone(sign * timedelta(hours=int(hours), minutes=int(minutes)))
        return parsed.replace(tzinfo=zone).isoformat()
    except ValueError:
        return None


def _inspect_one(path: Path, root: Path, relative: str) -> dict[str, Any]:
    record: dict[str, Any] = {
        "filename": path.name,
        "relative_path": relative,
        "suffix": path.suffix.lower(),
        "bytes": path.stat().st_size,
        "sha256": None,
        "readable": False,
        "width": None,
        "height": None,
        "format": None,
        "camera_model": None,
        "gps_present": None,
        "captured_at": None,
        "capture_time_raw": None,
        "error": None,
    }
    try:
        record["sha256"] = _sha256(path)
    except Exception as exc:  # pragma: no cover - 权限/IO 错误
        record["error"] = f"无法读取文件: {exc}"
        return record
    try:
        from PIL import Image, ExifTags
    except ImportError:  # pragma: no cover - 可选依赖
        record["error"] = "Pillow 未安装，无法验证可读性与 EXIF"
        return record
    try:
        with Image.open(path) as image:
            record["format"] = image.format
            record["width"], record["height"] = image.size
            image.verify()
        record["readable"] = True
    except Exception as exc:
        record["error"] = f"无法作为影像读取: {type(exc).__name__}: {exc}"
        return record
    try:
        with Image.open(path) as image:
            exif = image.getexif()
            model = exif.get(272) or exif.get(271)  # Model / Make
            if model:
                record["camera_model"] = str(model).strip("\x00 ").strip() or None
            gps_ifd = {}
            try:
                gps_ifd = exif.get_ifd(0x8825) or {}
            except Exception:
                gps_ifd = {}
            if gps_ifd or 34853 in exif:
                record["gps_present"] = True
            else:
                record["gps_present"] = False
            exif_ifd = {}
            try:
                exif_ifd = exif.get_ifd(0x8769) or {}
            except Exception:
                exif_ifd = {}
            raw_time = exif_ifd.get(36867) or exif_ifd.get(36868) or exif.get(306)
            raw_offset = exif_ifd.get(36881) or exif_ifd.get(36882)  # OffsetTimeOriginal / Digitized
            record["capture_time_raw"] = str(raw_time).strip("\x00 ").strip() if raw_time else None
            record["captured_at"] = _parse_exif_datetime(raw_time, raw_offset)
    except Exception:
        pass
    return record


def inventory_raw_photos(image_directory: Path) -> dict[str, Any]:
    """递归清点航片目录：可读性、重复、GPS/相机/采集时间与缺失项。

    返回字典保留阶段三字段 ``image_directory/image_count/total_bytes/
    suffix_counts/gps_tagged_images/camera_models/warnings``，并新增逐文件
    ``images``、重复组与缺失统计。``image_count`` 是发现的影像类文件总数
    （含不可读与重复），``unique_image_count`` 才是可重建的唯一可读影像数。
    """
    folder = Path(image_directory)
    if not folder.is_dir():
        raise PhotoPackageError("INPUT_MISSING", f"原始航片目录不存在：{folder.as_posix()}")
    warnings: list[str] = []
    paths = sorted(
        path for path in folder.rglob("*")
        if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
    )
    try:
        import PIL  # noqa: F401
    except ImportError:  # pragma: no cover
        warnings.append("未安装 Pillow，无法验证影像可读性或统计 EXIF；不能据此确认可重建")

    images = [
        _inspect_one(path, folder, path.relative_to(folder).as_posix())
        for path in paths
    ]
    readable = [item for item in images if item["readable"]]
    unreadable = [item for item in images if not item["readable"]]

    groups: dict[str, list[dict[str, Any]]] = {}
    for item in readable:
        groups.setdefault(item["sha256"], []).append(item)
    duplicate_groups = [
        {
            "sha256": sha,
            "count": len(items),
            "files": [entry["relative_path"] for entry in items],
        }
        for sha, items in groups.items() if len(items) > 1
    ]
    unique_readable = [items[0] for items in groups.values()]

    camera_models: list[str] = []
    for item in readable:
        model = item.get("camera_model")
        if model and model not in camera_models:
            camera_models.append(model)

    top_level = sum(1 for item in images if "/" not in item["relative_path"])
    gps_count: int | None = None
    if not any("Pillow" in warning for warning in warnings):
        gps_count = sum(1 for item in readable if item.get("gps_present"))

    missing = {
        "camera_model": sum(1 for item in readable if not item.get("camera_model")),
        "captured_at_timezone_aware": sum(1 for item in readable if not item.get("captured_at")),
        "gps_tag": sum(1 for item in readable if not item.get("gps_present")),
    }
    if not images:
        warnings.append("原始航片目录没有可识别的影像文件；空目录不得启动重建")
    if unreadable:
        warnings.append(f"{len(unreadable)} 个影像文件不可读，已列入 images 的 error 字段，不得送入重建")
    if duplicate_groups:
        warnings.append(
            f"检测到 {len(duplicate_groups)} 组内容重复文件（按 sha256），共多出 "
            f"{sum(group['count'] - 1 for group in duplicate_groups)} 份"
        )
    if readable and missing["gps_tag"]:
        warnings.append(f"{missing['gps_tag']} 张可读影像没有 EXIF GPS 标签，定位方式需人工说明")
    if readable and missing["camera_model"]:
        warnings.append(f"{missing['camera_model']} 张可读影像没有相机型号 EXIF")
    if readable and missing["captured_at_timezone_aware"]:
        warnings.append(
            f"{missing['captured_at_timezone_aware']} 张可读影像没有带时区的 EXIF 采集时间；"
            "需以航测记录补充，缺采集时间的资产禁止自动推理"
        )

    return {
        "inventory_version": "stage4-r1-photo-inventory-1.1",
        "image_directory": folder.as_posix(),
        "recursive": True,
        "image_count": len(images),
        "readable_count": len(readable),
        "unreadable_count": len(unreadable),
        "total_bytes": sum(item["bytes"] for item in images),
        "suffix_counts": {
            suffix: sum(1 for item in images if item["suffix"] == suffix)
            for suffix in sorted({item["suffix"] for item in images})
        },
        "gps_tagged_images": gps_count,
        "camera_models": camera_models,
        "unique_image_count": len(unique_readable),
        "duplicate_image_count": sum(len(items) - 1 for items in groups.values() if len(items) > 1),
        "duplicate_groups": duplicate_groups,
        "top_level_image_count": top_level,
        "nested_image_count": len(images) - top_level,
        "missing": missing,
        "images": images,
        "warnings": warnings,
    }


def _unique_name(basename: str, used: set[str]) -> str:
    candidate = basename
    stem, suffix = Path(basename).stem, Path(basename).suffix
    counter = 2
    while candidate.casefold() in used:
        candidate = f"{stem}__{counter}{suffix}"
        counter += 1
    used.add(candidate.casefold())
    return candidate


def _read_coordinate_rows(path: Path, columns: tuple[str, ...], label: str) -> list[dict[str, float]]:
    with Path(path).open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        header = reader.fieldnames or []
        missing = [name for name in columns if name not in header]
        if missing:
            raise PhotoPackageError("INPUT_INVALID", f"{label} 缺少列：{', '.join(missing)}")
        rows: list[dict[str, float]] = []
        for index, raw in enumerate(reader, start=2):
            if not any((value or "").strip() for value in raw.values()):
                continue
            try:
                values = {name: float(raw[name]) for name in columns}
            except (TypeError, ValueError) as exc:
                raise PhotoPackageError("INPUT_INVALID", f"{label} 第 {index} 行不是数值：{exc}") from exc
            if not all(math.isfinite(value) for value in values.values()):
                raise PhotoPackageError("INPUT_INVALID", f"{label} 第 {index} 行含 NaN/Inf")
            rows.append(values)
    if not rows:
        raise PhotoPackageError("INPUT_INVALID", f"{label} 没有任何坐标行")
    return rows


def _gcp_xy(path: Path) -> set[tuple[float, float]]:
    """读取 ODM gcp_list.txt 的平面坐标（前两列）；首行 CRS 被忽略。"""
    coordinates: set[tuple[float, float]] = set()
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        text = line.strip()
        if not text or text.upper().startswith("EPSG"):
            continue
        parts = text.split()
        try:
            coordinates.add((round(float(parts[0]), 6), round(float(parts[1]), 6)))
        except (IndexError, ValueError):
            continue
    return coordinates


def reconcile_reconstruction_inputs(raw_photos_dir: Path, flight_csv: Path) -> dict[str, Any]:
    """核对 R3 重建入口（目录顶层影像文件）与清单 included 行是否一致。"""
    raw_dir = Path(raw_photos_dir)
    if not raw_dir.is_dir():
        raise PhotoPackageError("INPUT_MISSING", f"平铺航片目录不存在：{raw_dir.as_posix()}")
    csv_path = Path(flight_csv)
    if not csv_path.is_file():
        raise PhotoPackageError("INPUT_MISSING", f"航片清单不存在：{csv_path.as_posix()}")
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        header = reader.fieldnames or []
        absent = [name for name in FLIGHT_CSV_COLUMNS if name not in header]
        if absent:
            raise PhotoPackageError("INPUT_INVALID", f"flight.csv 缺少列：{', '.join(absent)}")
        rows = list(reader)
    included = [row for row in rows if str(row.get("included", "")).strip().lower() in {"true", "1", "yes", "y"}]
    included_names = {row["filename"] for row in included}
    top_level = {
        path.name for path in raw_dir.iterdir()
        if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
    }
    nested = [
        path.relative_to(raw_dir).as_posix()
        for path in raw_dir.rglob("*")
        if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES and path.parent != raw_dir
    ]
    missing_top = sorted(included_names - top_level)
    unlisted = sorted(top_level - included_names)
    warnings: list[str] = []
    if missing_top:
        warnings.append(f"清单 included 但平铺目录顶层缺失 {len(missing_top)} 张：{missing_top[:5]}")
    if unlisted:
        warnings.append(f"平铺目录顶层有 {len(unlisted)} 张影像不在 included 清单中：{unlisted[:5]}")
    if nested:
        warnings.append(
            f"平铺目录仍有 {len(nested)} 张影像位于子目录；R3 现有重建入口只读顶层，会被漏掉"
        )
    consistent = not missing_top and not unlisted and not nested and len(included) == len(top_level)
    return {
        "status": "pass" if consistent else "warning",
        "included_rows": len(included),
        "top_level_images": len(top_level),
        "included_found_top_level": len(included_names & top_level),
        "missing_in_directory": missing_top,
        "unlisted_in_directory": unlisted,
        "nested_images": nested,
        "total_rows": len(rows),
        "warnings": warnings,
    }


def prepare_flight_directory(
    image_directory: Path,
    output_dir: Path,
    flight_csv: Path | None = None,
    *,
    event_id: str,
    study_area_id: str,
    source: str,
    license_id: str,
    flight_id: str = "flight-01",
    positioning_source: str = "unknown",
    display_allowed: str = "internal",
    captured_at: datetime | None = None,
    camera: str | None = None,
    gcp_path: Path | None = None,
    checkpoints_path: Path | None = None,
) -> dict[str, Any]:
    """把散放的原片整理成平铺无重名目录 + ``flight.csv``（含 included/exclusion_reason）。

    重复（按 sha256）与不可读文件不进入 ``raw_photos/``，但在清单中保留行并写明原因。
    操作记录的 ``captured_at`` 只用于补足没有带时区 EXIF 时间的照片。
    """
    if not event_id.strip() or not study_area_id.strip():
        raise PhotoPackageError("INPUT_INVALID", "event_id 与 study_area_id 不能为空")
    if not license_id.strip():
        raise PhotoPackageError("INPUT_INVALID", "license_id 不能为空；许可未核实不得整理发布")
    if positioning_source not in POSITIONING_SOURCES:
        raise PhotoPackageError("INPUT_INVALID", f"positioning_source 只能是 {sorted(POSITIONING_SOURCES)}")
    inventory = inventory_raw_photos(image_directory)
    if inventory["image_count"] == 0:
        raise PhotoPackageError("INPUT_MISSING", "原始航片目录没有可识别的影像文件；空目录不得启动重建")
    if captured_at is not None and (captured_at.tzinfo is None or captured_at.utcoffset() is None):
        raise PhotoPackageError("INPUT_INVALID", "captured_at 必须带时区")
    operator_time = captured_at.isoformat() if captured_at is not None else None

    out_dir = Path(output_dir)
    flat_dir = out_dir / "raw_photos"
    out_dir.mkdir(parents=True, exist_ok=True)
    flat_dir.mkdir(parents=True, exist_ok=True)
    csv_path = Path(flight_csv) if flight_csv is not None else out_dir / "flight.csv"
    csv_path.parent.mkdir(parents=True, exist_ok=True)

    source_dir = Path(image_directory)
    used_names: set[str] = set()
    sha_owner: dict[str, str] = {}
    rows: list[dict[str, str]] = []
    copied: list[str] = []
    for item in sorted(inventory["images"], key=lambda entry: entry["relative_path"]):
        included = False
        reason = ""
        flat_name = ""
        if not item["readable"]:
            reason = f"unreadable: {item.get('error') or 'unknown'}"
        elif item["sha256"] in sha_owner:
            reason = f"duplicate of {sha_owner[item['sha256']]}"
        else:
            included = True
            flat_name = _unique_name(item["filename"], used_names)
            sha_owner[item["sha256"]] = flat_name
            shutil.copy2(source_dir / item["relative_path"], flat_dir / flat_name)
            copied.append(flat_name)
        photo_time = item.get("captured_at") or operator_time or ""
        rows.append({
            "event_id": event_id,
            "study_area_id": study_area_id,
            "flight_id": flight_id,
            "filename": flat_name,
            "sha256": item.get("sha256") or "",
            "captured_at": photo_time,
            "camera": item.get("camera_model") or (camera or ""),
            "positioning_source": positioning_source,
            "gps_present": "" if item.get("gps_present") is None else str(bool(item["gps_present"])).lower(),
            "source": source,
            "license_id": license_id,
            "display_allowed": display_allowed,
            "included": str(included).lower(),
            "exclusion_reason": reason,
        })

    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(FLIGHT_CSV_COLUMNS))
        writer.writeheader()
        writer.writerows(rows)

    warnings: list[str] = []
    gcp_copied: Path | None = None
    checkpoint_copied: Path | None = None
    checkpoint_count: int | None = None
    if gcp_path is not None:
        source_gcp = Path(gcp_path)
        if not source_gcp.is_file():
            raise PhotoPackageError("INPUT_MISSING", f"GCP 文件不存在：{source_gcp.as_posix()}")
        gcp_copied = out_dir / "gcp_list.txt"
        shutil.copy2(source_gcp, gcp_copied)
    if checkpoints_path is not None:
        rows_cp = _read_coordinate_rows(Path(checkpoints_path), CHECKPOINT_COLUMNS, "检查点 CSV")
        checkpoint_count = len(rows_cp)
        if gcp_path is not None and gcp_copied is not None:
            shared = _gcp_xy(gcp_copied)
            reused = [
                row for row in rows_cp
                if (round(row["reference_x"], 6), round(row["reference_y"], 6)) in shared
            ]
            if reused:
                raise PhotoPackageError(
                    "INPUT_INVALID",
                    "检查点的参考坐标与参与解算的 GCP 重合；不得用控制点代替独立检查点",
                )
        checkpoint_copied = out_dir / "checkpoints.csv"
        shutil.copy2(checkpoints_path, checkpoint_copied)
        if checkpoint_count < 5:
            warnings.append(f"独立检查点只有 {checkpoint_count} 个，少于建议的最少 5 个分散稳定点")

    reconciliation = reconcile_reconstruction_inputs(flat_dir, csv_path)
    included_count = len(copied)
    missing_time = sum(1 for row in rows if row["included"] == "true" and not row["captured_at"])
    gps_included = sum(1 for row in rows if row["included"] == "true" and row["gps_present"] == "true")
    if missing_time:
        warnings.append(f"{missing_time} 张入选照片缺带时区采集时间，需以航测记录补充")
    if inventory["duplicate_image_count"]:
        warnings.append(f"已剔除 {inventory['duplicate_image_count']} 份内容重复文件")
    warnings.extend(reconciliation["warnings"])
    summary = {
        "event_id": event_id,
        "study_area_id": study_area_id,
        "flight_id": flight_id,
        "source_directory": source_dir.as_posix(),
        "raw_photos_directory": flat_dir.as_posix(),
        "flight_csv": csv_path.as_posix(),
        "image_count": inventory["image_count"],
        "readable_count": inventory["readable_count"],
        "included_count": included_count,
        "excluded_count": len(rows) - included_count,
        "duplicate_excluded": inventory["duplicate_image_count"],
        "unreadable_excluded": inventory["unreadable_count"],
        "reconstruction_top_level_images": reconciliation["top_level_images"],
        "counts_match": reconciliation["status"] == "pass",
        "gps_tagged_included": gps_included,
        "included_missing_captured_at": missing_time,
        "positioning_source": positioning_source,
        "license_id": license_id,
        "display_allowed": display_allowed,
        "gcp_list": gcp_copied.as_posix() if gcp_copied else None,
        "checkpoints_csv": checkpoint_copied.as_posix() if checkpoint_copied else None,
        "checkpoint_count": checkpoint_count,
        "reconciliation": reconciliation,
        "warnings": warnings,
        "status": "pass" if reconciliation["status"] == "pass" else "warning",
    }
    (out_dir / "photo_inventory.json").write_text(
        json.dumps(
            {"schema_version": "2.0", "event_id": event_id, "inventory": inventory, "flight": summary},
            ensure_ascii=False, indent=2,
        ) + "\n",
        encoding="utf-8",
    )
    return summary
