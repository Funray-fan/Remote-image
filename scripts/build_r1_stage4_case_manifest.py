"""生成阶段四 R1 主/备案例数据清单与范围图（读取本地已取得的数据）。

输出：
- docs/stage4/r1_delivery/02_data_manifest/r1_stage4_case_data.json   （可提交的纯文本清单）
- docs/stage4/r1_delivery/01_docs/figures/r1_stage4/<case>_scope.png （范围图，EPSG:32650 米制）

本地大影像不提交 Git；清单记录来源、许可、状态、缺口与展示范围。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SYNTHETIC_ORTHO = "tests/fixtures/stage3_synthetic/ortho_source.tif"


def _size(path: Path) -> int | None:
    return path.stat().st_size if path.exists() else None


def _prep(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _layers_count(path: Path) -> int | None:
    try:
        import pyogrio

        info = pyogrio.read_info(path)
        return int(info["features"])
    except Exception:
        return None


def build_catalog() -> dict:
    zz_radar = ROOT / "outputs/haihe_2023_r1_v1/zhuozhou_2023_flood/radar_prepared"
    zz_optical = ROOT / "outputs/haihe_2023_r1_v1/zhuozhou_2023_flood/optical_prepared"
    tj_radar = ROOT / "outputs/haihe_2023_r1_v1/tianjin_2023_flood/radar_prepared"
    tj_optical = ROOT / "outputs/haihe_2023_r1_v1/tianjin_2023_flood/optical_prepared"
    zz_prep = _prep(zz_radar / "preparation.json")
    zz_opt_prep = _prep(zz_optical / "preparation.json")
    tj_prep = _prep(tj_radar / "preparation.json")
    tj_opt_prep = _prep(tj_optical / "preparation.json")
    ctx_zz = ROOT / "outputs/haihe_2023_flood_context_v1/zhuozhou_2023_flood"
    ctx_tj = ROOT / "outputs/haihe_2023_flood_context_v1/tianjin_2023_flood"
    osm = ROOT / "data/external/haihe_2023_r1_v1/stage1_archive/data/external/osm/geojson"
    zz_focus = ROOT / "outputs/haihe_2023_r1_v1/zhuozhou_2023_flood/focus_area.geojson"
    tj_focus = ROOT / "outputs/haihe_2023_flood_context_v1/tianjin_2023_flood/focus_area.geojson"

    def rel(path: Path) -> str:
        return path.relative_to(ROOT).as_posix()

    common_limits = [
        "工作范围框是检索/分析用的近似矩形，不是官方灾害范围或行政边界；不能解释为受灾范围",
        "卫星影像为区域背景/候选证据，不等于已核实的灾损或道路阻断结论",
        "绝对定位精度未经独立检查点验证（无真实检查点数据）",
    ]
    cases = [
        {
            "role": "primary",
            "event_id": "zhuozhou_2023_flood",
            "title": "涿州 2023 年海河流域洪水（重点区工作范围框）",
            "study_area": {
                "study_area_id": zz_prep["study_area_id"],
                "boundary_path": rel(zz_focus),
                "crinsic": "EPSG:4326",
                "coordinate_reference_system": "EPSG:4326",
                "bbox_wgs84": [115.9, 39.4, 116.1, 39.6],
                "evidence": "focus_area.geojson properties: working focus box, not official disaster/admin/basin boundary",
            },
            "choosing_reason": "团队前三阶段的主线洪水案例：已有同事件雷达/光学配准产物、OSM 建筑/道路上下文与阶段一洪水候选结果，可作为主案例对照。",
            "datasets": {
                "radar": [{
                    "name": "Sentinel-1 RTC VV 前后时相（已配准派生）",
                    "status": "usable",
                    "paths": [rel(zz_radar / n) for n in ("pre_event.tif", "post_event.tif", "valid_mask.tif", "preparation.json", "tile_windows.json")],
                    "source": "Copernicus Sentinel-1 RTC（VV）",
                    "source_url": "https://planetarycomputer.microsoft.com/dataset/sentinel-1-rtc",
                    "license_id": "Copernicus Sentinel data",
                    "acquired_at": {"pre": zz_prep["acquired_at"]["pre_event"], "post": zz_prep["acquired_at"]["post_event"]},
                    "product_level": "RTC gamma0 线性功率（沿用阶段一记录；非 sigma0_db）",
                    "bands": zz_prep["bands"], "pixel_size_m": zz_prep["grid"]["pixel_size_x_m"],
                    "coordinate_reference_system": zz_prep["target_crs"],
                    "grid": f"{zz_prep['grid']['width']}x{zz_prep['grid']['height']}",
                    "valid_pixels": zz_prep["valid_pixel_count"],
                    "bytes": sum(_size(zz_radar / n) or 0 for n in ("pre_event.tif", "post_event.tif")),
                    "limitations": ["原始单景 RTC 未随本仓库保存（仅保已配准派生与阶段一记录）", "派生为前期 R1 受控产物，第四阶段可直接复用或按新 GridSpec 重跑 prepare_pair"],
                }],
                "optical": [{
                    "name": "Sentinel-2 L2A 前后时相（已配准派生，R/G/B/NIR）",
                    "status": "usable",
                    "paths": [rel(zz_optical / n) for n in ("pre_event.tif", "post_event.tif", "valid_mask.tif", "preparation.json")] + [rel(ROOT / "data/external/haihe_2023_r1_v1/optical/zhuozhou_2023_flood")],
                    "source": "Copernicus Sentinel-2 L2A（S2A_50SMJ_20230716 / S2A_50SMJ_20230815）",
                    "source_url": "https://earth-search.aws.element84.com/v1/collections/sentinel-2-l2a",
                    "license_id": "Copernicus Sentinel data",
                    "acquired_at": {"pre": zz_opt_prep["acquired_at"]["pre_event"], "post": zz_opt_prep["acquired_at"]["post_event"]},
                    "product_level": "L2A 源 DN 未做反射率定标；10 m，云掩膜后可用比例前 99.77% / 后 97.36%",
                    "bands": zz_opt_prep["bands"], "pixel_size_m": zz_opt_prep["grid"]["pixel_size_x_m"],
                    "coordinate_reference_system": zz_opt_prep["target_crs"],
                    "grid": f"{zz_opt_prep['grid']['width']}x{zz_opt_prep['grid']['height']}",
                    "valid_pixels": zz_opt_prep["valid_pixel_count"],
                    "limitations": ["仅为区域目视参照/背景；10 m 不满足冻结建筑损毁模型 0.1–1.0 m 输入", "不是洪水范围真值，后时相不是洪峰过境时刻"],
                }],
                "aerial_photos": [{
                    "name": "真实重叠无人机原始航片", "status": "missing", "paths": [],
                    "limitations": ["本机无本项目无人机航片；无 raw_photos/、flight.csv、gcp_list.txt、checkpoints.csv", "原始航片重建（T01）尚不具备实测条件"],
                }],
                "ortho": [{
                    "name": "真实无人机正射", "status": "missing", "paths": [],
                    "limitations": ["无同事件真实正射；tests/fixtures/stage3_synthetic 的合成正射仅用于流程验收（event_id=stage3_synthetic_ortho，is_substitute=true），不得作为本案例影像"],
                }],
                "buildings": [{
                    "name": "OSM 建筑面（研究区上下文，选中要素）", "status": "usable",
                    "paths": [rel(ctx_zz / "buildings.gpkg"), rel(osm / "zhuozhou/zhuozhou_osm_features_buildings.geojson")],
                    "source": "OpenStreetMap contributors", "license_id": "ODbL-1.0",
                    "features_selected": _layers_count(ctx_zz / "buildings.gpkg"),
                    "features_source": _layers_count(osm / "zhuozhou/zhuozhou_osm_features_buildings.geojson"),
                    "coordinate_reference_system": "EPSG:32650（context.gpkg）；源 GeoJSON 为 EPSG:4326",
                    "id_field": "source_id（原始 osm_type:osm_id；非项目 building_id）",
                    "limitations": ["未绘制/未收录区域不代表没有建筑；不是灾损标签", "提取日期以阶段一记录为准，可能非灾时最新"],
                }],
                "roads": [{
                    "name": "OSM 道路线（研究区上下文，选中要素）", "status": "usable",
                    "paths": [rel(ctx_zz / "roads.gpkg"), rel(osm / "zhuozhou/zhuozhou_osm_features_roads.geojson")],
                    "source": "OpenStreetMap contributors", "license_id": "ODbL-1.0",
                    "features_selected": _layers_count(ctx_zz / "roads.gpkg"),
                    "features_source": _layers_count(osm / "zhuozhou/zhuozhou_osm_features_roads.geojson"),
                    "coordinate_reference_system": "EPSG:32650",
                    "limitations": ["道路存在不等于灾时可通行；无权威阻断状态/时间，阻断须现场核实"],
                }],
                "rescue_points": [{
                    "name": "OSM 救援/避难相关点（原始要素）", "status": "acquired",
                    "paths": [rel(osm / "zhuozhou/zhuozhou_osm_features_rescue_points.geojson")],
                    "source": "OpenStreetMap contributors", "license_id": "ODbL-1.0",
                    "features_source": _layers_count(osm / "zhuozhou/zhuozhou_osm_features_rescue_points.geojson"),
                    "comment": "研究区上下文筛选后为 0 个（阶段一 context_manifest）；原始文件有要素但未投影到项目 point_type 语义，不能直接当已确认救援点",
                    "limitations": ["未形成经过确认的 point_id/point_type=rescue_base|target 清单；救援点缺失导致路线决策不完整"],
                }],
                "truth": [{
                    "name": "建筑损毁/洪水范围独立真值", "status": "missing", "paths": [],
                    "limitations": ["无同事件人工标注或权威灾损真值；xBD 等独立事件标签不得当作涿州真值"],
                }],
            },
            "gaps": ["无真实无人机航片/正射（R3 重建与 R2 核查待数据）", "无独立检查点", "无建筑损毁真值", "救援点未确认", "原始单景雷达未留存，仅派生可用"],
            "display_policy": {
                "public_display": "allow with attribution（Copernicus/OSM 署名）",
                "restrictions": ["不得把工作框/候选水体表述为官方灾情", "不得将合成正射或示例数据标为涿州真实影像"],
            },
            "limitations": common_limits,
        },
        {
            "role": "backup",
            "event_id": "tianjin_2023_flood",
            "title": "天津 2023 年海河流域洪水（重点区工作范围框）",
            "study_area": {
                "study_area_id": tj_prep["study_area_id"],
                "boundary_path": rel(tj_focus),
                "coordinate_reference_system": "EPSG:4326",
                "bbox_wgs84": [116.82, 39.05, 117.06, 39.25],
            },
            "choosing_reason": "同一海河洪水季、同类数据源；本机同时保有原始 S1 RTC 双时相（可直接重跑 prepare_pair）、原始 S2 与阶段一准备好的派生雷达/光学，适合作为主案例数据不足时的备选。",
            "datasets": {
                "radar": [{
                    "name": "Sentinel-1 RTC VV 原始双时相 + 已配准派生",
                    "status": "usable",
                    "paths": [
                        "data/external/haihe_2023_r1_v1/radar/tianjin_2023_flood/S1A_IW_GRDH_1SDV_20230724T101344_20230724T101409_049564_05F5BB_rtc/vv.tif",
                        "data/external/haihe_2023_r1_v1/radar/tianjin_2023_flood/S1A_IW_GRDH_1SDV_20230805T101345_20230805T101410_049739_05FB20_rtc/vv.tif",
                        rel(tj_radar / "pre_event.tif"), rel(tj_radar / "post_event.tif"), rel(tj_radar / "valid_mask.tif"), rel(tj_radar / "preparation.json"),
                    ],
                    "source": "Copernicus Sentinel-1 RTC（VV）", "license_id": "Copernicus Sentinel data",
                    "acquired_at": {"pre": tj_prep["acquired_at"]["pre_event"], "post": tj_prep["acquired_at"]["post_event"]},
                    "product_level": "RTC gamma0 线性功率（沿用阶段一记录）",
                    "bands": tj_prep["bands"], "pixel_size_m": tj_prep["grid"]["pixel_size_x_m"],
                    "coordinate_reference_system": tj_prep["target_crs"],
                    "grid": f"{tj_prep['grid']['width']}x{tj_prep['grid']['height']}",
                    "valid_pixels_prepared": tj_prep["valid_pixel_count"],
                    "limitations": ["辐射量线性值未转换 dB；做洪水阈值前由 R2 负责波段/单位约定"],
                }],
                "optical": [{
                    "name": "Sentinel-2 L2A 前后时相原始（S2B_50SMJ_20230718 / 20230817）+ 已配准派生",
                    "status": "usable",
                    "paths": [rel(tj_optical / "pre_event.tif"), rel(tj_optical / "post_event.tif"), rel(tj_optical / "valid_mask.tif"), rel(tj_optical / "preparation.json"),
                              rel(ROOT / "data/external/haihe_2023_r1_v1/optical/tianjin_2023_flood")],
                    "source": "Copernicus Sentinel-2 L2A", "license_id": "Copernicus Sentinel data",
                    "acquired_at": {"pre": tj_opt_prep["acquired_at"]["pre_event"], "post": tj_opt_prep["acquired_at"]["post_event"]},
                    "product_level": "L2A 源 DN；10 m 区域背景", "bands": tj_opt_prep["bands"],
                    "pixel_size_m": tj_opt_prep["grid"]["pixel_size_x_m"], "coordinate_reference_system": tj_opt_prep["target_crs"],
                    "grid": f"{tj_opt_prep['grid']['width']}x{tj_opt_prep['grid']['height']}", "valid_pixels": tj_opt_prep["valid_pixel_count"],
                    "limitations": ["10 m 不满足冻结损毁模型 0.1–1.0 m 输入；仅作区域参照"],
                }],
                "aerial_photos": [{"name": "真实重叠无人机原始航片", "status": "missing", "paths": [], "limitations": ["本机无本项目无人机航片"]}],
                "ortho": [{"name": "真实无人机正射", "status": "missing", "paths": [], "limitations": ["无真实正射；合成样例不属本案例"]}],
                "buildings": [{
                    "name": "OSM 建筑面（研究区上下文，选中要素）", "status": "usable",
                    "paths": [rel(ctx_tj / "buildings.gpkg"), rel(osm / "tianjin/tianjin_osm_features_buildings.geojson")],
                    "source": "OpenStreetMap contributors", "license_id": "ODbL-1.0",
                    "features_selected": _layers_count(ctx_tj / "buildings.gpkg"),
                    "features_source": _layers_count(osm / "tianjin/tianjin_osm_features_buildings.geojson"),
                    "coordinate_reference_system": "EPSG:32650", "limitations": ["未收录不代表没有建筑；不是灾损标签"],
                }],
                "roads": [{
                    "name": "OSM 道路线（研究区上下文，选中要素）", "status": "usable",
                    "paths": [rel(ctx_tj / "roads.gpkg"), rel(osm / "tianjin/tianjin_osm_features_roads.geojson")],
                    "source": "OpenStreetMap contributors", "license_id": "ODbL-1.0",
                    "features_selected": _layers_count(ctx_tj / "roads.gpkg"),
                    "features_source": _layers_count(osm / "tianjin/tianjin_osm_features_roads.geojson"),
                    "coordinate_reference_system": "EPSG:32650", "limitations": ["道路存在不等于灾时可通行；无权威阻断状态"],
                }],
                "rescue_points": [{
                    "name": "OSM 救援/避难相关点（原始要素）", "status": "acquired",
                    "paths": [rel(osm / "tianjin/tianjin_osm_features_rescue_points.geojson")],
                    "source": "OpenStreetMap contributors", "license_id": "ODbL-1.0",
                    "features_source": _layers_count(osm / "tianjin/tianjin_osm_features_rescue_points.geojson"),
                    "limitations": ["未确认 point_type=rescue_base|target 的项目救援点清单；不得直接把 OSM 点当已确认救援资源"],
                }],
                "truth": [{"name": "建筑损毁/洪水范围独立真值", "status": "missing", "paths": [], "limitations": ["无同事件人工真值或权威灾损标注"]}],
            },
            "gaps": ["无真实无人机航片/正射", "无独立检查点", "无建筑损毁真值", "救援点未确认", "光学 10 m 不能用于冻损模型自动推理"],
            "display_policy": {"public_display": "allow with attribution（Copernicus/OSM 署名）", "restrictions": ["不得把工作框/候选水体表述为官方灾情"]},
            "limitations": common_limits,
        },
    ]
    return {
        "manifest_type": "r1_stage4_case_data",
        "schema_version": "2.0",
        "contract": "第四阶段任务书 v1.1（R1 数据准备、登记与配准）",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "generated_by": "scripts/build_r1_stage4_case_manifest.py",
        "note": "数据清单是本地盘点与交付索引，不替代 v2 资产台账 assets.json；大影像不入 Git。",
        "display_policy_summary": {
            "satellite": "Copernicus Sentinel data：免费开放、署名、不得暗示 EC/ESA 认可",
            "osm": "ODbL-1.0，署名 OpenStreetMap contributors",
            "uav": "无真实无人机数据；合成样例仅流程验证，is_substitute=true，不得称灾区精度",
        },
        "cases": cases,
        "flow_check_only": [{
            "event_id": "stage3_synthetic_ortho",
            "status": "synthetic_substitute",
            "asset_source": SYNTHETIC_ORTHO,
            "note": "仓库合成正射（EPSG:32650、0.1 m、RGB、带 NoData 带）只用于验收登记/裁切/配准检查流程，不代表任何真实灾区精度",
            "existing_docs": "docs/data/R1_STAGE3_ORTHO.md",
        }],
    }


def draw_scope(catalog: dict) -> list[Path]:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import geopandas as gpd
    import rasterio
    from shapely.geometry import box

    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    out_dir = ROOT / "docs/stage4/r1_delivery/01_docs/figures/r1_stage4"
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for case in catalog["cases"]:
        event = case["event_id"]
        short = "zhuozhou" if event.startswith("zhuozhou") else "tianjin"
        focus = gpd.read_file(case["study_area"]["boundary_path"]).to_crs("EPSG:32650")
        radar = ROOT / f"outputs/haihe_2023_r1_v1/{event}/radar_prepared/pre_event.tif"
        optical = ROOT / f"outputs/haihe_2023_r1_v1/{event}/optical_prepared/pre_event.tif"
        ctx = ROOT / f"outputs/haihe_2023_flood_context_v1/{event}"
        buildings = gpd.read_file(ctx / "buildings.gpkg")
        roads = gpd.read_file(ctx / "roads.gpkg")
        with rasterio.open(radar) as ds:
            rb = box(*ds.bounds)
        with rasterio.open(optical) as ds:
            ob = box(*ds.bounds)
        fig, ax = plt.subplots(figsize=(7.6, 6.2), dpi=140)
        gpd.GeoSeries([rb], crs="EPSG:32650").boundary.plot(ax=ax, color="#1f77b4", linewidth=2.2, label="S1 VV 雷达范围（10 m，已配准）")
        gpd.GeoSeries([ob], crs="EPSG:32650").boundary.plot(ax=ax, color="#2ca02c", linewidth=1.8, linestyle="--", label="S2 光学范围（10 m，已配准）")
        roads.plot(ax=ax, color="#bbbbbb", linewidth=0.25, alpha=0.7)
        centroids = buildings.copy()
        centroids["geometry"] = centroids.geometry.representative_point()
        centroids.plot(ax=ax, color="#ff7f0e", markersize=3.5, alpha=0.7, label=f"OSM 建筑（选中 {len(buildings)} 个）")
        focus.boundary.plot(ax=ax, color="#d62728", linewidth=2.0, label="研究区工作范围框")
        ax.set_title(f"R1 阶段四范围图：{case['title']}\nCRS EPSG:32650 · 无真实无人机航片/正射（缺口）", fontsize=10)
        ax.set_xlabel("X (m, EPSG:32650)")
        ax.set_ylabel("Y (m, EPSG:32650)")
        ax.legend(loc="lower left", fontsize=7, framealpha=0.9)
        ax.ticklabel_format(useOffset=False, style="plain")
        ax.tick_params(labelsize=7)
        fig.tight_layout()
        path = out_dir / f"{short}_scope.png"
        fig.savefig(path)
        plt.close(fig)
        written.append(path)
    return written


def main() -> None:
    catalog = build_catalog()
    target = ROOT / "docs/stage4/r1_delivery/02_data_manifest/r1_stage4_case_data.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    figures = draw_scope(catalog)
    print("catalog:", target)
    for path in figures:
        print("figure:", path)


if __name__ == "__main__":
    main()
