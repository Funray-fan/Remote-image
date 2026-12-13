"""第三阶段 R2：抽样、人工判读导入、空间质检和道路状态交接。"""

from __future__ import annotations

import csv
import json
import math
import random
from urllib.parse import urlparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import geopandas as gpd
import rasterio
from pyproj import CRS
from shapely.geometry import Point

from remote_image.core.contracts import (
    CheckItem, RasterAsset, ResultMeta, ReviewQAReport, ReviewRecord,
    ReviewResult, ReviewSpec, ReviewTemplate,
)
from remote_image.core.serialization import to_payload
from remote_image.core.validation import validate_contract


FIELDS = (
    "event_id", "object_type", "object_id", "x", "y", "review_status",
    "damage_class", "road_status", "confirmation", "source", "evidence_uri",
    "reviewer_id", "reviewed_at", "expires_at", "notes",
)


def _metric_crs(crs) -> CRS:
    value = CRS.from_user_input(crs)
    if not value.is_projected or any(abs(axis.unit_conversion_factor - 1) > 1e-9 for axis in value.axis_info):
        raise ValueError("人工核查需要以米为单位的投影坐标系")
    return value


def _layer(path: Path, label: str, crs: CRS, kind: str) -> gpd.GeoDataFrame:
    if not Path(path).is_file():
        raise ValueError(f"{label} 文件不存在: {path}")
    frame = gpd.read_file(path)
    if frame.crs is None or CRS.from_user_input(frame.crs) != crs:
        raise ValueError(f"{label} CRS 与正射影像不一致")
    id_field = "building_id" if kind == "building" else "edge_id" if "edge_id" in frame else "road_id"
    if id_field not in frame:
        raise ValueError(f"{label} 缺少 {id_field}")
    ids = frame[id_field].astype(str).str.strip()
    if ids.eq("").any() or frame[id_field].isna().any() or ids.duplicated().any():
        raise ValueError(f"{label} ID 必须非空且唯一")
    accepted = {"Polygon", "MultiPolygon"} if kind == "building" else {"LineString", "MultiLineString"}
    if (frame.geometry.isna() | frame.geometry.is_empty | ~frame.geometry.is_valid | ~frame.geom_type.isin(accepted)).any():
        raise ValueError(f"{label} 包含无效或错误类型的几何")
    return frame.assign(_review_id=ids)


def _raster(ortho: RasterAsset):
    validate_contract(ortho)
    if not Path(ortho.path).is_file():
        raise ValueError("正射影像文件不存在")
    src = rasterio.open(ortho.path)
    if src.crs is None or CRS.from_user_input(src.crs) != CRS.from_user_input(ortho.coordinate_reference_system):
        src.close()
        raise ValueError("正射影像 CRS 与资产记录不一致")
    _metric_crs(src.crs)
    return src


def _visible(src, point: Point) -> bool:
    try:
        row, col = src.index(point.x, point.y)
        return (0 <= row < src.height and 0 <= col < src.width
                and bool(src.dataset_mask(window=rasterio.windows.Window(col, row, 1, 1))[0, 0]))
    except (ValueError, rasterio.errors.RasterioError):
        return False


def _sample(frame: gpd.GeoDataFrame, n: int, src, seed: int) -> tuple[list[tuple[str, Point]], int]:
    eligible = []
    for _, row in frame.iterrows():
        point = row.geometry.representative_point()
        if _visible(src, point):
            eligible.append((row["_review_id"], point))
    eligible.sort(key=lambda item: item[0])
    if len(eligible) <= n:
        return eligible, len(eligible)
    # 4x4 空间分层，轮流从非空格抽取，避免样本集中于一角。
    bounds = src.bounds
    cells: dict[tuple[int, int], list[tuple[str, Point]]] = defaultdict(list)
    for item in eligible:
        point = item[1]
        col = min(3, max(0, int(4 * (point.x - bounds.left) / (bounds.right - bounds.left))))
        row = min(3, max(0, int(4 * (point.y - bounds.bottom) / (bounds.top - bounds.bottom))))
        cells[(row, col)].append(item)
    rng = random.Random(seed)
    for group in cells.values():
        rng.shuffle(group)
    selected = []
    while len(selected) < n:
        active = [cell for cell in sorted(cells) if cells[cell]]
        if not active:
            break
        for cell in active:
            if len(selected) == n:
                break
            selected.append(cells[cell].pop())
    return selected, len(eligible)


def create_review_layer(ortho: RasterAsset, buildings: Path, roads: Path | None,
                        spec: ReviewSpec, output_path: Path) -> ReviewTemplate:
    validate_contract(spec)
    if spec.review_as_of > datetime.now(timezone.utc):
        raise ValueError("review_as_of 不能在未来")
    with _raster(ortho) as src:
        crs = _metric_crs(src.crs)
        building_frame = _layer(buildings, "buildings", crs, "building")
        road_frame = _layer(roads, "roads", crs, "road") if roads else None
        chosen_buildings, building_count = _sample(building_frame, spec.sample_n, src, spec.seed)
        chosen_roads, road_count = _sample(road_frame, spec.road_sample_n, src, spec.seed + 1) if road_frame is not None else ([], 0)
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        for kind, chosen in (("building", chosen_buildings), ("road", chosen_roads)):
            for identifier, point in chosen:
                writer.writerow(dict(event_id=spec.event_id, object_type=kind, object_id=identifier,
                    x=f"{point.x:.6f}", y=f"{point.y:.6f}", review_status="pending",
                    damage_class="", road_status="", confirmation="unconfirmed", source=ortho.asset_id,
                    evidence_uri="", reviewer_id="", reviewed_at="", expires_at="", notes=""))
    template = ReviewTemplate(spec.event_id, output_path, tuple(item[0] for item in chosen_buildings),
        len(chosen_buildings), spec.seed, building_count, spec.sampling_strategy,
        tuple(item[0] for item in chosen_roads), len(chosen_roads), road_count)
    validate_contract(template)
    study_ids = set(building_frame["study_area_id"].dropna().astype(str)) if "study_area_id" in building_frame else set()
    if len(study_ids) > 1:
        raise ValueError("buildings 包含多个 study_area_id")
    manifest = {**to_payload(template), "orthophoto": to_payload(ortho),
        "study_area_id": next(iter(study_ids), "unknown"),
        "review_as_of": spec.review_as_of.isoformat(),
        "reason": "没有落在正射有效像元上的可核查对象" if not chosen_buildings and not chosen_roads else None}
    output_path.with_suffix(".manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return template


def _time(text: str, label: str) -> datetime | None:
    if not text:
        return None
    try:
        value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError(f"{label} 必须是 ISO 8601 时间") from error
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{label} 必须带时区")
    return value


def _evidence_exists(uri: str, parent: Path) -> bool:
    parsed = urlparse(uri)
    if parsed.scheme in {"http", "https"}:
        return bool(parsed.netloc)
    if parsed.scheme == "file":
        return Path(parsed.path).is_file()
    if parsed.scheme:
        return False
    candidate = Path(uri)
    return (candidate if candidate.is_absolute() else parent / candidate).is_file()


def _records(path: Path) -> list[dict[str, str]]:
    with Path(path).open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None or not set(FIELDS) <= set(reader.fieldnames):
            raise ValueError(f"核查表缺少字段: {sorted(set(FIELDS) - set(reader.fieldnames or []))}")
        return [{key: (row[key] or "").strip() for key in FIELDS} for row in reader]


def _record(row: dict[str, str], event_id: str, reviewer_id: str) -> ReviewRecord:
    if row["event_id"] != event_id:
        raise ValueError("核查表混入不同事件")
    if row["reviewer_id"] and row["reviewer_id"] != reviewer_id:
        raise ValueError("核查表 reviewer_id 与导入参数不一致")
    item = ReviewRecord(event_id=event_id, object_type=row["object_type"], object_id=row["object_id"],
        review_status=row["review_status"], damage_class=row["damage_class"] or None,
        road_status=row["road_status"] or None, confirmation=row["confirmation"],
        source=row["source"], evidence_uri=row["evidence_uri"] or None, reviewer_id=reviewer_id,
        reviewed_at=_time(row["reviewed_at"], "reviewed_at"),
        expires_at=_time(row["expires_at"], "expires_at"), notes=row["notes"] or "未填写")
    validate_contract(item)
    if item.review_status == "pending" and (item.confirmation != "unconfirmed" or item.reviewed_at or item.evidence_uri or item.damage_class or item.road_status):
        raise ValueError("待核查行不能带有结论或证据")
    if item.review_status == "reviewed":
        if not item.reviewed_at or not item.evidence_uri:
            raise ValueError("已判读行必须有带时区的时间和证据")
        if item.object_type == "building" and item.damage_class is None:
            raise ValueError("已判读建筑必须填写 damage_class")
        if item.object_type == "road" and item.road_status is None:
            raise ValueError("已判读道路必须填写 road_status")
    if item.review_status == "cannot_determine" and (item.confirmation != "unconfirmed" or item.damage_class or item.road_status):
        raise ValueError("无法判定行不得声明确认状态或损毁等级")
    if item.expires_at and item.reviewed_at and item.expires_at <= item.reviewed_at:
        raise ValueError("expires_at 必须晚于 reviewed_at")
    return item


def ingest_review(review_file: Path, event_id: str, reviewer_id: str) -> ReviewResult:
    if not event_id.strip() or not reviewer_id.strip():
        raise ValueError("event_id 和 reviewer_id 不能为空")
    rows = _records(review_file)
    for index, row in enumerate(rows, 2):
        try:
            _record(row, event_id, reviewer_id)
            float(row["x"]); float(row["y"])
            if not all(math.isfinite(float(row[key])) for key in ("x", "y")):
                raise ValueError("坐标必须是有限数")
        except (ValueError, TypeError) as error:
            raise ValueError(f"第 {index} 行无效: {error}") from error
    manifest = Path(review_file).with_suffix(".manifest.json")
    ortho_id, study_area_id = "", "unknown"
    if manifest.is_file():
        info = json.loads(manifest.read_text(encoding="utf-8"))
        if info.get("event_id") != event_id:
            raise ValueError("模板 manifest 事件不一致")
        expected = {("building", x) for x in info.get("sample_ids", [])} | {("road", x) for x in info.get("road_sample_ids", [])}
        actual = {(r["object_type"], r["object_id"]) for r in rows}
        if actual != expected or len(actual) != len(rows):
            raise ValueError("核查表对象集合与抽样模板不一致")
        ortho_id = info.get("orthophoto", {}).get("asset_id", "")
        study_area_id = info.get("study_area_id", "unknown")
    destination = Path(review_file).with_name("review_imported.csv")
    if destination.resolve() == Path(review_file).resolve():
        raise ValueError("不能把已导入表作为原始核查表")
    with destination.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({**row, "reviewer_id": reviewer_id})
    meta = ResultMeta("2.0", event_id, study_area_id, (ortho_id,) if ortho_id else (),
        "manual_uav_review", "1.0", {"reviewer_id": reviewer_id, "row_count": len(rows),
        "template_manifest": str(manifest) if manifest.is_file() else None},
        warnings=("人工判读仍须经过空间 QA；导入不等于确认。",))
    result = ReviewResult({"review_table": destination}, meta)
    validate_contract(result)
    return result


def _assess(review: ReviewResult, buildings: Path, roads: Path | None,
            tolerance: float, crs: CRS, src=None) -> tuple[list[dict], list[dict]]:
    if not 0 <= tolerance <= 1000:
        raise ValueError("snap_tolerance_m 必须在 0 到 1000 米")
    rows = _records(review.artifacts["review_table"])
    layers = {"building": _layer(buildings, "buildings", crs, "building")}
    if roads is not None:
        layers["road"] = _layer(roads, "roads", crs, "road")
    lookup = {kind: {row["_review_id"]: row.geometry for _, row in frame.iterrows()}
              for kind, frame in layers.items()}
    issues, accepted = [], []
    counts = Counter((row["object_type"], row["object_id"]) for row in rows)
    now = datetime.now(timezone.utc)
    for index, row in enumerate(rows, 2):
        reasons = []
        key = (row["object_type"], row["object_id"])
        if counts[key] != 1:
            reasons.append("duplicate_id")
        try:
            item = _record(row, review.meta.event_id, review.meta.parameters["reviewer_id"])
        except (ValueError, KeyError) as error:
            issues.append({"row": index, "object_type": key[0], "object_id": key[1], "code": "invalid_record", "message": str(error)})
            continue
        geometry = lookup.get(item.object_type, {}).get(item.object_id)
        if geometry is None:
            reasons.append("unknown_object_id")
        try:
            point = Point(float(row["x"]), float(row["y"]))
            if not math.isfinite(point.x) or not math.isfinite(point.y):
                raise ValueError
        except ValueError:
            point = None
            reasons.append("invalid_coordinates")
        if geometry is not None and point is not None and geometry.distance(point) > tolerance:
            reasons.append("outside_snap_tolerance")
        if src is not None and point is not None and not _visible(src, point):
            reasons.append("outside_valid_orthophoto")
        if item.reviewed_at and item.reviewed_at > now:
            reasons.append("future_review")
        if item.expires_at and item.expires_at <= now:
            reasons.append("expired_review")
        if item.evidence_uri and not _evidence_exists(item.evidence_uri, Path(review.artifacts["review_table"]).parent):
            reasons.append("evidence_not_found")
        if item.review_status == "reviewed" and item.confirmation == "confirmed" and item.road_status == "unknown":
            reasons.append("unknown_road_cannot_be_confirmed")
        for reason in reasons:
            issues.append({"row": index, "object_type": key[0], "object_id": key[1], "code": reason, "message": reason})
        if not reasons:
            accepted.append({"record": item, "point": point, "geometry": geometry})
    return accepted, issues


def qa_review(review: ReviewResult, ortho: RasterAsset, buildings: Path,
              roads: Path | None, snap_tolerance_m: float) -> ReviewQAReport:
    validate_contract(review)
    with _raster(ortho) as src:
        accepted, issues = _assess(review, buildings, roads, snap_tolerance_m, _metric_crs(src.crs), src)
    statuses = Counter(entry["record"].review_status for entry in accepted)
    warnings = []
    if statuses["pending"]:
        warnings.append(f"{statuses['pending']} 个对象尚未人工判读")
    if statuses["cannot_determine"]:
        warnings.append(f"{statuses['cannot_determine']} 个对象无法判定")
    if ortho.is_substitute:
        warnings.append("正射影像是替代数据，不能据此声称完成真实灾区核查")
    status = "fail" if issues else "warning" if warnings else "pass"
    path = Path(review.artifacts["review_table"]).with_name("review_qa.json")
    issues_path = path.with_name("review_issues.json")
    report = ReviewQAReport(status=status,
        checks=(CheckItem("record_and_spatial", "fail" if issues else "pass", 0, len(issues), "记录、位置、证据、有效期和重复 ID"),),
        metrics={"row_count": len(accepted) + len({issue["row"] for issue in issues}),
                 "accepted": len(accepted), "issues": len(issues), "pending": statuses["pending"],
                 "reviewed": statuses["reviewed"], "cannot_determine": statuses["cannot_determine"]},
        warnings=tuple(warnings), artifacts={"issues": issues_path})
    validate_contract(report)
    issues_path.write_text(json.dumps(issues, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    path.write_text(json.dumps(to_payload(report), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def join_uav_review(buildings: Path, roads: Path | None, review: ReviewResult,
                    snap_tolerance_m: float, output_dir: Path) -> ReviewResult:
    validate_contract(review)
    manifest_path = review.meta.parameters.get("template_manifest")
    if not manifest_path or not Path(manifest_path).is_file():
        raise ValueError("关联前必须提供原始模板 manifest，以核对正射与抽样对象")
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    ortho_info = manifest["orthophoto"]
    ortho = RasterAsset(asset_id=ortho_info["asset_id"], path=Path(ortho_info["path"]),
        acquired_at=_time(ortho_info["acquired_at"], "acquired_at"), source=ortho_info["source"],
        coordinate_reference_system=ortho_info["coordinate_reference_system"],
        pixel_size_m=ortho_info["pixel_size_m"], bands=tuple(ortho_info["bands"]),
        footprint=Path(ortho_info["footprint"]) if ortho_info["footprint"] else None,
        source_type=ortho_info["source_type"], is_substitute=ortho_info["is_substitute"],
        quality_notes=ortho_info["quality_notes"])
    report = qa_review(review, ortho, buildings, roads, snap_tolerance_m)
    if report.status == "fail":
        raise ValueError(f"人工核查 QA 未通过: {Path(review.artifacts['review_table']).with_name('review_qa.json')}")
    with _raster(ortho) as src:
        crs = _metric_crs(src.crs)
        accepted, _ = _assess(review, buildings, roads, snap_tolerance_m, crs, src)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    review_path = output_dir / "review_result.gpkg"
    road_path = output_dir / "road_state_updates.gpkg"
    columns = ["event_id", "object_type", "object_id", "review_status", "damage_class", "road_status",
        "confirmation", "source", "evidence_uri", "reviewer_id", "reviewed_at", "expires_at", "notes", "geometry"]
    all_rows, road_rows = [], []
    for entry in accepted:
        item = entry["record"]
        row = {key: getattr(item, key) for key in columns if key != "geometry"}
        for key in ("reviewed_at", "expires_at"):
            row[key] = row[key].isoformat() if row[key] else None
        row["geometry"] = entry["geometry"]
        all_rows.append(row)
        if item.object_type == "road" and item.review_status == "reviewed" and item.confirmation == "confirmed" and item.road_status in {"open", "blocked"}:
            road_rows.append(row.copy())
    for path, rows in ((review_path, all_rows), (road_path, road_rows)):
        frame = gpd.GeoDataFrame(rows, columns=columns, geometry="geometry", crs=crs)
        frame.to_file(path, driver="GPKG", index=False)
    result = ReviewResult({"review_table": Path(review.artifacts["review_table"]),
        "review_layer": review_path, "review_result": review_path, "road_state_updates": road_path,
        "review_qa": Path(review.artifacts["review_table"]).with_name("review_qa.json")},
        ResultMeta("2.0", review.meta.event_id, review.meta.study_area_id, review.meta.input_asset_ids,
            "manual_uav_review", "1.0", {**review.meta.parameters,
            "accepted_road_updates": len(road_rows), "review_rows": len(all_rows)},
            warnings=tuple(report.warnings)))
    validate_contract(result)
    return result
