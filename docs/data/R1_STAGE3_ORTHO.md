# 阶段三 R1：无人机正射登记、裁切与交接

本文记录协作契约（v1.5 阶段三 R1 行，v1.6 沿用）在本仓库的实现、产物和验收方式。
机器契约版本为 2.0，公共对象以 `src/remote_image/core/contracts.py` 和 `schemas/v2/` 为准。

## 1 职责边界

R1 在阶段三只做“**已经有正射**之后的登记与空间准备”：

| 做 | 不做 |
|---|---|
| 登记正射来源、许可、采集时间、校验值、CRS、`source_type` | 不运行空三/稠密重建（R3 的 `build_orthomosaic`） |
| 按研究区裁切到目标投影 CRS，产出标准 `RasterAsset` | 不判定正射覆盖、空洞、清晰度和绝对定位精度（R3 的 `check_orthomosaic`） |
| 计算有效范围并写 GeoJSON，供核查模板/地图使用 | 不生成人工核查结论（R2） |
| 清点原始航片目录，供 R3 的 `OrthomosaicRequest` 使用 | 不复制或改写原始航片 |

替代数据（公开正射、示例正射）保留真实 `source_type`，并设 `is_substitute=true`；
合成样例只能验收系统流程，不能宣称完成真实灾区精度验证。

## 2 函数与行为

实现文件 `src/remote_image/modules/data/ortho.py`，`interfaces.py` 只做签名绑定。

| 函数 | 行为 |
|---|---|
| `register_asset(asset, record, catalog) -> AssetRecord` | 校验 `asset_id` 一致；缺 `sha256` 时按文件补算；缺 `spatial_coverage` 时用 footprint/path 填充；按 `asset_id` 覆盖更新，不产生重复条目 |
| `update_asset_status(catalog, asset_id, status, note=None) -> AssetRecord` | 只允许 `planned→verified→acquired→usable` 向前流转；`note` 追加到 `limitations` 并去重 |
| `clip_to_area(asset, area, target_crs, output_path, resampling) -> RasterAsset` | 裁到研究区、转到目标 CRS、生成新 `asset_id`（`<源>_clip`）、写 `<stem>_footprint.geojson` 与 `<stem>_valid_extent.geojson`；输入文件 sha256 不变 |
| `study_area_from_file(boundary, identifier=None, crs=None) -> StudyArea` | 从 GeoJSON/GeoPackage 读 CRS，避免手填；与文件 CRS 冲突直接报错 |
| `validate_clipped_ortho(source, clipped, area, target_crs, source_sha256) -> RasterValidationReport` | 独立复读产物，检查 CRS、波段、像元、有效像元、研究区覆盖、范围不越界和“未改写输入” |
| `register_stage3_ortho(...) -> Stage3OrthoBundle` | 一次完成登记→裁切→质检→登记产物→写台账/元数据/报告 |
| `inventory_raw_photos(image_directory) -> dict` | 清点原片数量、字节、后缀、EXIF GPS 命中与相机型号，不移动文件 |

`clip_to_area` 的硬性规则：

- 目标 CRS 必须是**投影坐标系**（面积/距离需要米制）；经纬度只用于交换和展示。
- 输出路径与输入相同直接拒绝，绝不覆盖源正射。
- 支持北向上网格；旋转/倾斜仿射明确拒绝，不静默按错网格输出。
- 未声明 NoData 的源不会伪造哨兵值：输出写内部掩膜，并以有效范围矢量交接。
- 同 CRS 时网格对齐源像元；换 CRS 时按源分辨率投影推导目标分辨率。

错误码沿用契约：`INPUT_MISSING`、`INPUT_INVALID`、`CRS_MISMATCH`、`NO_VALID_PIXELS`、
`PROCESSING_FAILED`，统一由 `OrthoRegistrationError.code` 暴露。

## 3 资产台账格式

`assets.json` 由本模块写入，`schema_version` 固定 `"2.0"`：

```json
{
  "schema_version": "2.0",
  "event_id": null,
  "updated_at": "2026-12-11T01:00:00+00:00",
  "assets": [
    {"asset": {"...RasterAsset": "..."}, "record": {"...AssetRecord": "..."}}
  ]
}
```

每条 `asset`/`record` 分别通过 `schemas/v2/raster-asset.schema.json` 与
`asset-record.schema.json` 校验；读到 v1 台账或未知版本直接报错，不静默混用。

## 4 产物清单

`outputs/<event_id>/stage3/`（本实现默认目录由 `--output-dir` 指定）：

| 文件 | 内容 | 机器校验 |
|---|---|---|
| `ortho.tif` | 裁切到研究区、目标投影 CRS 的正射（带内部掩膜、波段描述和来源标签） | CRS/像元/波段/掩膜 |
| `ortho_asset.json` | 裁切后 `RasterAsset` | `raster-asset.schema.json` |
| `ortho_footprint.geojson` | 裁切范围（EPSG:4326，RFC 7946） | 几何有效 |
| `ortho_valid_extent.geojson` | 有效像元范围（含缺口，EPSG:4326） | 几何有效、`valid_fraction` |
| `ortho_source_footprint.geojson` | 源正射范围 | 几何有效 |
| `ortho_clip_report.json` | `RasterValidationReport`：checks/metrics/warnings/artifacts | `raster-validation-report.schema.json` |
| `ortho_metadata.json` | `ResultMeta`：事件、研究区、输入资产、方法、参数、警告 | `result-meta.schema.json` |
| `assets.json` | 源正射与裁切资产的登记台账 | 逐条 schema 校验 |
| `uav_raw_inventory.json` | 可选：原始航片清点结果 | 事件一致 |

`ortho_quality.json`（R3 的 `OrthomosaicQualityReport`）不在这里生成，由 R3 在
R1 登记/裁切之后对 `ortho_asset.json` 指向的文件执行 `check_orthomosaic`。

## 5 运行方式

合成样例（只验证流程，`is_substitute=true`）：

```bash
python scripts/generate_stage3_ortho_fixture.py

python scripts/register_stage3_ortho.py \
  --event-id stage3_synthetic_ortho \
  --ortho tests/fixtures/stage3_synthetic/ortho_source.tif \
  --study-area tests/fixtures/stage3_synthetic/study_area.geojson \
  --study-area-id stage3_synthetic_area \
  --target-crs EPSG:32650 \
  --output-dir outputs/stage3_synthetic_ortho \
  --source "Synthetic ortho fixture (repo test data)" \
  --license-id synthetic-fixture \
  --source-type uav_orthomosaic --substitute \
  --acquired-at 2026-11-20T02:30:00Z
```

真实交接时把 `--ortho` 换成 R3 交付的正射，并填写 `--source`、`--license-id`、
`--acquired-at`、`--source-url`；有原始航片时加 `--raw-photos <目录>`。
`--json` 输出机器可读摘要；质检 `fail` 时命令返回 1。

## 6 测试与验收

```bash
python -m pytest tests/unit/r1/test_stage3_ortho.py -q
```

覆盖项：

- 台账：sha256/coverage 自动补全、同 ID 幂等覆盖、状态只能向前、ID 不一致报错；
- 裁切：换 CRS、范围落在研究区内、`source_type`/`is_substitute`/采集时间保留、
  输入 sha256 不变、footprint 为 EPSG:4326、有效范围出现 NoData 缺口；
- 错误路径：覆盖输入、目标为地理坐标系、研究区与正射无重叠、文件缺失、无 CRS；
- 覆盖不足：研究区大于正射范围时报 `study_area_coverage` 警告与实测比例，
  不把未覆盖区域静默当成“无灾情”；
- 端到端：九个交接件全部落盘并通过各自 v2 schema；台账中源资产 `acquired`、
  裁切资产 `usable`；原片清点计数正确；
- 研究区 CRS 取自文件，与显式声明冲突时报 `CRS_MISMATCH`。

阶段三验收中属于 R1 的部分：正射 GeoTIFF 的 CRS/覆盖有效、来源与许可可追溯、
替代标记真实、有效范围与报告可复核。绝对定位精度必须等 R3 的独立检查点结果，
本模块不提供也无从推断。

## 7 数据现状与限制

- 仓库当前**没有**项目无人机正射；`tests/fixtures/stage3_synthetic/` 是合成样例，
  仅用于验收流程，任何截图或报表不得据此声称灾区精度。
- 已有公开/合作正射与 R3 生成的正射走同一条登记路径，只需改 `--source-type`
  （`public_orthomosaic`/`uav_orthomosaic`）和 `--source`/`--license-id`。
- 无原始航片时不需要 `--raw-photos`；`OrthomosaicRequest` 的 `image_directory` 由
  R3 使用，R1 只提供清点结果和许可记录。
- 研究区与正射仅部分重叠时，报告给出 `study_area_coverage` 警告：
  未覆盖部分不得解释为“无灾情”，核查与地图必须显示该缺口。

## 8 上下游交接

| 方向 | 内容 | 接收方检查 |
|---|---|---|
| R3 → R1 | 正射 GeoTIFF、处理日志、初始质量记录 | 本模块登记来源/许可/hash/时间/CRS/`source_type` 后裁切 |
| R1 → R3 | `ortho_asset.json`、`ortho.tif`、有效范围、报告 | R3 对登记/裁切后的资产执行 `check_orthomosaic` |
| R1 → R2 | 标准正射与有效范围 | 创建 `ReviewTemplate`（抽样不得落到有效范围外） |
| R1 → C1/C3 | `assets.json`、`ortho_metadata.json`、报告 | 编排、图层清单和展示可直接引用，不再猜文件位置 |
