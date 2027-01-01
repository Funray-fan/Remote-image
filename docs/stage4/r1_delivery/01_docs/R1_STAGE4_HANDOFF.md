# R1 阶段四：数据准备、登记与配准 — 交付说明与验收证据

依据：`docs/STAGE4_TEAM_ACCEPTANCE.md`（第四阶段任务书 v1.1）与
`docs/stage4/interfaces.md`（函数、参数与数据流 v1.1）的 R1 部分（R1-01 至 R1-05）。
分支 `feature/r1-stage4-data`，基线 `integration/stage3`（46e0fb6 / 21b4f76）。
机器契约仍为 v2（`schemas/v2`、`core/contracts.py`），本轮未改动公共对象。

## 1 函数状态总览

| 编号 | 函数 | 基线状态 | 本轮结果 | 测试 |
|---|---|---|---|---|
| R1-01 | `inventory_raw_photos(image_directory)` | 已接入 | 升级：递归清点 + 可读性 + sha256 去重 + EXIF（相机/采集时间/GPS）+ 缺失统计；新增平铺目录/flight.csv/重建数核对 | `tests/unit/r1/test_stage4_photos.py`（6） |
| R1-02 | `register_stage3_ortho(...)` | 已接入 | 保持实现，回归通过；仍按契约登记、裁切、质检 | `tests/unit/r1/test_stage3_ortho.py`（11，含 3 项 R1-01 旧行为） |
| R1-03 | `validate_clipped_ortho(...)` | 已接入 | 保持不变；外框/掩膜两套口径分别由本函数与 R3 `measure_aoi_coverage` 报告 | 同上 |
| R1-04 | `prepare_pair(...)` | 待补齐 | **已实现**：两期影像共同网格 + 联合有效掩膜，拒绝无重叠/无投影/无共同有效像元 | `tests/unit/r1/test_stage4_prepare_pair.py`（6） |
| R1-05 | `prepare_model_inputs(...)` | 待补齐 | **已实现**：按 `ModelInputSpec` 选带/排序、分辨率与来源校验、裁到研究区、两期同网格、tile 索引 | `tests/unit/r1/test_stage4_model_inputs.py`（3 + 7 子用例） |

附加（R1 工作内容第 3 条的支撑工具，不改契约签名）：
`modules/data/registration.py::check_registration_points(...)`，测试 `tests/unit/r1/test_stage4_registration.py`（5）。
另新增 `modules/data/photos.py` 承载 R1-01 的平铺/清单/核对逻辑，`ortho.inventory_raw_photos` 仍保留在契约
规定的 `modules.data.ortho` 路径并委托给它。

R1 测试合计 **32 passed / 7 subtests passed**（其中阶段四新增 20 项）：

```bash
PYTHONPATH=src python -m pytest tests/unit/r1 -q
```

全量 `pytest tests -q` 在项目 `.venv` 下：254 passed / 5 skipped / 73 subtests passed；
3 个与本轮无关的用例因该虚拟环境缺 `torch`、`networkx` 无法收集或失败（C2 final adapter、stage3 路网/道路交接），
不是本轮改动引入；在具备这些依赖的环境中应重新运行确认。

## 2 R1-01 航片清点与平铺（`modules/data/photos.py`）

`inventory_raw_photos(image_directory)` 递归扫描 `*.jpg/jpeg/png/tif/tiff`：

- 保留旧返回字段：`image_directory, image_count, total_bytes, suffix_counts, gps_tagged_images, camera_models, warnings`
- 新增：`readable_count/unreadable_count, unique_image_count, duplicate_image_count, duplicate_groups,
  top_level_image_count, nested_image_count, missing{camera_model,captured_at_timezone_aware,gps_tag},
  images[]`（每张：相对路径、sha256、字节、可读、宽高、相机、GPS、带时区采集时间或 null、error）。
- 关键语义：`image_count` 是发现的影像文件总数（含重复/损坏）；`unique_image_count` 才是可重建的唯一可读影像数；
  EXIF 时间无 `OffsetTime*` 时不伪造时区，记为缺失（`captured_at=null`）。
- 空目录：返回 0 与警告；`prepare_flight_directory` 直接 `INPUT_MISSING`，不启动重建。

新函数（供 R1 工作内容第 2 条与 R3 交接）：

| 函数 | 作用 |
|---|---|
| `prepare_flight_directory(image_directory, output_dir, *, event_id, study_area_id, source, license_id, flight_id, positioning_source, display_allowed, captured_at, camera, gcp_path, checkpoints_path)` | 按 sha256 去重、剔除不可读文件；把入选原片复制为**平铺无重名**的 `raw_photos/`（同名自动 `__2` 改名，不覆盖）；原目录不动；写 `flight.csv`（14 列，与 `docs/stage4/templates/R1-航片清单.csv` 一致，含 `included/exclusion_reason`）、`photo_inventory.json`；可选复制 `gcp_list.txt` 与 `checkpoints.csv` |
| `reconcile_reconstruction_inputs(raw_photos_dir, flight_csv)` | 核对 flight.csv `included=true` 行数 == `raw_photos/` **顶层**影像文件数（R3 现有 `build_orthomosaic` 只读顶层）；发现缺失、未列出的顶层文件、子目录残留时 `warning` 并列出文件名 |

其他约束：`license_id` 必填；`positioning_source ∈ {GNSS,RTK,PPK,unknown}`；
检查点四列必须为有限数值；若检查点参考坐标与 `gcp_list.txt` 坐标重合 → `INPUT_INVALID`
（不得用参与解算的控制点充当独立检查点）；入选照片缺带时区采集时间会写入 warnings。

CLI：`python scripts/prepare_stage4_flight.py --help`（参数见 `--help`，输出 `status/included/…/reconstruction inputs/match`）。

## 3 R1-04 `prepare_pair`（`modules/data/preparation.py`，`interfaces.prepare_pair` 已绑定）

```python
prepare_pair(pre, post, area, target_crs, grid, resampling, output_dir) -> PreparedInputs
```

- 校验：目标 CRS 必须为米制投影；`GridSpec` 的 transform/宽高/像元必须自洽（`pixel_size_x_m == |a|` 等）；
  研究区与网格有面积交叠；两期源文件存在且有 CRS；两期波段数一致；`resampling` 属于 v2 枚举。
- 处理：每期按网格窗口读出源像元 → `reproject` 到目标网格（逐波段，保留源 dtype/NoData/波段描述）；
  有效掩膜用“源 dataset_mask 最近邻重投影”，**不把 dst_nodata 传入掩膜重投影**（避免 GDAL 把 0 当无效背景写回），
  再与 NoData 判定、研究区面内 `geometry_mask` 取交；联合有效 = pre ∧ post ∧ area。
- 输出：`pre_event.tif`、`post_event.tif`（同 CRS/transform/宽高，带内部掩膜）、`valid_mask.tif`（uint8 1/0）、
  `preparation.json`（input_asset_ids、grid、resampling、有效像元统计、警告、时间戳）。
- 返回 `PreparedInputs(pre_event=派生 pre, post_event=派生 post, study_area_id, grid, valid_mask)`；
  派生 `RasterAsset`：新 `asset_id=<源>_prepared`，保留 `acquired_at/source/source_type/is_substitute`，`pixel_size_m=max(px,py)`。
- 拒绝：无重叠/研究区无交集 → `INPUT_INVALID`；CRS 缺失 → `CRS_MISMATCH`；无共同有效像元 → `NO_VALID_PIXELS`
  （并删除已写的两幅影像，不留空壳）；网格不自洽 → `GRID_MISMATCH`；文件缺失 → `INPUT_MISSING`。
- 源 CRS 不同时按目标网格重投影（测试覆盖 EPSG:3857 → EPSG:32650）；灾后时间早于灾前只 warning（时相顺序由调用方 C1 校验）。

真实数据冒烟（本机 `docs/stage4/r1_delivery/03_evidence/prepare_pair_tianjin/`）：天津原始 S1 RTC VV 双时相
（2023-07-24 / 2023-08-05，EPSG:32650，10 m，2078×2222）经 `prepare_pair` 得到
`valid_pixels=4,602,549 / 4,617,316`（`valid_fraction=0.996802`），与前期 `tianjin_2023_flood/radar_prepared`
记录的 `valid_pixel_count=4,602,549` 一致；耗时约 1.1 s。

## 4 R1-05 `prepare_model_inputs`（`modules/data/model_inputs.py`，`interfaces.prepare_model_inputs` 已绑定）

```python
prepare_model_inputs(pre_event, post_event, area, spec, output_dir) -> PreparedInputs
```

- 本版模型**必需灾前影像**：`pre_event is None` → `INPUT_MISSING`。
- 规格校验（`ModelInputSpec`）：`bands` 非空且不重复；像元区间 `0<min<=max`；`tile_size_px>0`；
  `nodata_policy` 非空；`normalization` 为有限数值字典。**不把 `nodata_policy` 限死为枚举**
  （冻结清单实际为 `mask_invalid_pixels`）。
- 来源校验：`asset.source_type` 必须属于 `spec.sensors`（如 `satellite`）；UAV 正射送卫星模型 → `INPUT_INVALID`
  且不写任何输出。这是 R1 入口的第一道闸；C2 的 `check_applicability` 仍是最终裁决。
- 时相：两期采集时间齐全且 post<pre → `INPUT_INVALID`。
- 选带：按 `spec.bands` 的名字顺序选带并**重排**（源 `B,G,R` → 输出 `R,G,B`），缺带 → `INPUT_INVALID`。
- 分辨率：灾后影像原生像元（按 CRS 单位换算为米）必须落在 `[pixel_size_min_m, pixel_size_max_m]`，
  越界 → `INPUT_INVALID`（如实测把涿州 10 m Sentinel-2 送冻结清单 0.1–1.0 m 规格：被拒）。
- 输出：以灾后栅格为基准裁到研究区（`rasterio.mask.mask` 保留原生网格）；灾前重投影到同网格（bilinear，掩膜 nearest）；
  写 `pre_event.tif`、`post_event.tif`、`valid_mask.tif`（研究区 ∩ 两期有效）、`tile_windows.json`（tile_id/row/col/高宽/bounds）、
  `preparation.json`（bands/sensors/grid/归一化记录/tile_size/valid 统计/warnings）。
  **归一化不做**：`spec.normalization` 原样记录，`normalization_applied=false`，留给 C2 适配器按其清单约定执行。
- 返回 `PreparedInputs`（同上结构，`bands` 为 `spec.bands`，`grid.pixel_size_*` 为米）。

真实数据拒绝证据：`docs/stage4/r1_delivery/03_evidence/model_inputs/model_inputs_zhuozhou_s2_rejection.json`
（涿州 S2 10 m + 冻结 v2 清单 → `INPUT_INVALID: 灾后影像像元尺寸 (10, 10) m 超出模型输入规格 [0.1, 1] m`）。
正例（0.5 m 合成 RGB）见单元测试与 `docs/stage4/r1_delivery/03_evidence/`。

## 5 同名点配准检查（`modules/data/registration.py`）

```python
check_registration_points(ortho, checkpoints, target_crs, *, output_dir=None, gcp_path=None, minimum_points=5, draw_figure=True) -> RasterValidationReport
```

- 输入四列 `reference_x, reference_y, measured_x, measured_y`（同一米制投影，残差 = measured − reference）；
  目标 CRS 必须是米制投影且与正射 CRS 相同；`reference` 与 GCP 坐标重合 → `INPUT_INVALID`。
- 指标：`point_count, evaluable_point_count, rmse_m, max_error_m, mean_error_m, mean_dx_m, mean_dy_m,
  target_crs, outside_valid_extent_rows, central_point_count, edge_point_count`。
- 落在正射**有效像元之外**（含 NoData 空洞）的点列为“无法判读”（给出行号），不计入残差；无点可判读 → `fail`；
  点数 < `minimum_points` → warning。
- `output_dir` 给出时写 `registration_check.json`（`RasterValidationReport` v2）与 `registration_check.png`
  （正射底图 + 检查点误差着色 + 编号）。CLI：`python scripts/stage4_registration_check.py ...`。
- 注意：仓库内只有**合成**正射与为演示构造的合成点（`docs/stage4/r1_delivery/03_evidence/registration_demo/`，得到
  RMSE 0.173 m / max 0.224 m / 6 点中 1 点落在 NoData 带无法判读），它只证明工具算得对，**不是任何真实案例的精度证据**；
  真实案例尚无独立检查点，RMSE 状态为“未知”。

## 6 已知限制与未完结项

- 本机没有本项目真实重叠无人机航片/真实正射；R1 工作内容第 2 条的真实航片清点、平铺、重建项（T01）仍待数据，
  本轮交付清点/打包工具 + 合成自检 + 缺口清单，不虚报真实重建。
- 两个真实案例的独立检查点、建筑损毁真值、已确认救援点均缺；`r1_stage4_case_data.json` 按事实标 `missing/acquired`。
- `validate_raster`、`preprocess_sar` 仍是基线占位（不在阶段四 R1-01..05 清单内）；本轮未改。
- `prepare_model_inputs` 的归一化按清单约定由 C2 执行；跨传感器自动分级仍受 C2 适用性闸门控制，R1 不授予推理资格。

## 7 交接

| 接收方 | 交付物 |
|---|---|
| R3 | 平铺 `raw_photos/`、`flight.csv`（included 数与顶层影像数一致）、可选 `gcp_list.txt`、`checkpoints.csv`；登记后 `ortho_asset.json/ortho.tif/ortho_valid_extent.geojson` |
| R2 | `PreparedInputs`（pre/post/valid_mask/grid）或 `prepare_model_inputs` 输出与 `preparation.json`；`valid_mask.tif`；置信边界说明 |
| C1 | `assets.json`、`ortho_metadata.json`、`ortho_clip_report.json`、`preparation.json`；错误码（`INPUT_MISSING/INPUT_INVALID/CRS_MISMATCH/NO_VALID_PIXELS/GRID_MISMATCH/PROCESSING_FAILED`） |
| C2 | `prepare_model_inputs` 输出（band 顺序按 spec）、`tile_windows.json`、`preparation.json`（归一化记录，未应用） |

回执：`docs/stage4/r1_delivery/04_receipts/r1_function_receipt.csv`（按 `函数交接与验收.csv` 的 R1 五行填写；复核人/结论留空待下游签认）。
