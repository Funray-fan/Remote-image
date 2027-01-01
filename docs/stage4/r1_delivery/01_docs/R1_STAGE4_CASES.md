# 研究区与数据来源（阶段四 R1 初稿）

对应任务书 v1.1 R1「工作内容」第 1–3 条与 12 月 31 日 / 1 月 15 日交付项。
配套机器可读清单：`docs/stage4/r1_delivery/02_data_manifest/r1_stage4_case_data.json`（下称“数据清单”）。

> 结论先行：前三阶段的真实数据都在卫星侧（Sentinel-1 雷达、Sentinel-2 光学、OSM 建筑/道路）；
> **本机没有任何本届项目采集的重叠无人机航片，也没有同事件真实正射、独立检查点或建筑损毁真值**。
> 阶段三的 `tests/fixtures/stage3_synthetic/ortho_source.tif` 是合成样例（`is_substitute=true`），
> 不属于任何真实案例，只能验证流程。真实航片重建（T01）继续待数据，不虚报。

## 1 主案例与备选案例

| 角色 | event_id | 研究区 study_area_id | 工作范围框（WGS84） | 选它的理由 |
|---|---|---|---|---|
| 主案例 | `zhuozhou_2023_flood` 涿州 2023 年海河流域洪水 | `zhuozhou_2023_flood_focus` | 115.9–116.1°E，39.4–39.6°N | 前三阶段主线：已有同事件雷达/光学配准产物、OSM 建筑/道路、阶段一洪水候选结果，便于连续对照 |
| 备选案例 | `tianjin_2023_flood` 天津 2023 年海河流域洪水 | `tianjin_2023_flood_focus` | 116.82–117.06°E，39.05–39.25°N | 同一海河洪水季、同源数据；本机**同时保有原始 S1 RTC 双时相**（可直接重跑 `prepare_pair`）、原始 S2 与派生数据，主案例数据不足时可切换 |

- 两个事件各自独立事件编号，不混用；工作范围框是分析/检索用的近似矩形，**不是**官方灾害范围、行政边界或流域边界。
- 阶段边界声明：涿州、天津、xBD 训练样本、个人光学图、模拟路网是彼此独立的案例，不得拼成同一场灾害的实测故事；
  xBD 的损毁标签只用于模型训练/独立评估，不作为本清单中任一洪水事件的“真值”。
- 范围图（EPSG:32650 米制，东西南北向）：
  - 主案例：`docs/stage4/r1_delivery/01_docs/figures/r1_stage4/zhuozhou_scope.png`
  - 备选：`docs/stage4/r1_delivery/01_docs/figures/r1_stage4/tianjin_scope.png`

   图中红色 = 研究区工作范围框；蓝色实线 = S1 VV 雷达范围（10 m，已配准）；绿色虚线 = S2 光学范围
  （10 m，已配准）；灰线 = OSM 道路；橙点 = 研究区内选中的 OSM 建筑。图中明确标注“无真实无人机航片/正射（缺口）”。

## 2 数据来源与许可

| 数据 | 来源 | 许可 / 署名 | 公开展示范围 |
|---|---|---|---|
| Sentinel-1 RTC（VV，gamma0 线性功率） | Copernicus / Planetary Computer RTC（Sentinel-1 RTC 集合） | `Copernicus Sentinel data`——免费开放，署名，不暗示 EC/ESA 认可 | 可公开展示并署名；原始大影像不入 Git |
| Sentinel-2 L2A（R/G/B/NIR，10 m，源 DN） | Copernicus / Earth Search `sentinel-2-l2a` | 同上 | 同上；仅作区域参照 |
| OSM 建筑 / 道路 / 救援相关点 | OpenStreetMap contributors | `ODbL-1.0`，署名 OpenStreetMap contributors；派生数据沿用 ODbL | 可展示并署名；不得暗示 OSM 认可结论 |
| 无人机航片/正射 | 本项目自采（应保留原件、相机、时间、定位、控制点/检查点、许可） | 尚未取得 → `missing` | 无真实数据；合成样例仅流程验收且须标 `is_substitute=true` |
| 真实检查点、损毁真值 | — | 尚未取得 → `missing` | 不得把 GCP 或合成点充当精度证据 |

获取与许可记录见数据清单每个 dataset 的 `source / license_id / acquired_at / status / limitations`；
阶段一的原始下载清单另见 `data/manifests/r1_stage1_delivery.json` 与本机 `outputs/haihe_2023_r1_v1/`。

## 3 主备案例数据现状（八类逐项）

### 3.1 主案例 涿州 `zhuozhou_2023_flood`

| 类别 | 状态 | 本地位置（项目相对路径） | 实测要点 |
|---|---|---|---|
| 雷达 | usable（派生） | `outputs/haihe_2023_r1_v1/zhuozhou_2023_flood/radar_prepared/`：`pre_event.tif`、`post_event.tif`、`valid_mask.tif`、`preparation.json`、`tile_windows.json` | S1 RTC VV；前 2023-07-24T10:14:22Z / 后 2023-08-05T10:14:23Z；EPSG:32650；10 m；1746×2240；有效 3,817,485 像元；原始单景 RTC 未留存，仅派生可用 |
| 光学 | usable（区域参照） | `outputs/haihe_2023_r1_v1/zhuozhou_2023_flood/optical_prepared/`；原始 `data/external/haihe_2023_r1_v1/optical/zhuozhou_2023_flood/` | S2 L2A；前 2023-07-16 / 后 2023-08-15；R/G/B/NIR；10 m；1745×2240；云掩膜后可用比例 99.77% / 97.36%；**10 m 不满足冻结损毁模型 0.1–1.0 m 规格**，只作背景 |
| 航片 | **missing** | — | 无 `raw_photos/`、`flight.csv`、`gcp_list.txt`、`checkpoints.csv` |
| 正射 | **missing** | — | 无同事件真实正射；合成样例不属于本案例 |
| 建筑 | usable（上下文） | `outputs/haihe_2023_flood_context_v1/zhuozhou_2023_flood/buildings.gpkg`（1972 个选中要素）；原始 `data/external/haihe_2023_r1_v1/stage1_archive/data/external/osm/geojson/zhuozhou/zhuozhou_osm_features_buildings.geojson`（4698） | OSM ODbL；EPSG:32650；`source_id` 稳定编号，不等于项目 `building_id`；未绘制区域不代表没有建筑，不是灾损标签 |
| 路网 | usable（上下文） | `outputs/haihe_2023_flood_context_v1/zhuozhou_2023_flood/roads.gpkg`（3219 选中）；原始 OSM roads 14949 | OSM ODbL；道路存在 ≠ 灾时可通行；无权威阻断状态，未知不写成 blocked/open |
| 救援点 | acquired（未确认） | 原始 `.../osm/geojson/zhuozhou/zhuozhou_osm_features_rescue_points.geojson`（4）；研究区筛选后 0 个 | 没有经过确认的 `point_id/point_type=rescue_base|target` 清单；不能把 OSM 点直接当救援资源，路线决策缺失该分量 |
| 可用真值 | **missing** | — | 无同事件人工/权威洪水范围或建筑损毁真值；无独立检查点 |

### 3.2 备选案例 天津 `tianjin_2023_flood`

| 类别 | 状态 | 本地位置（项目相对路径） | 实测要点 |
|---|---|---|---|
| 雷达 | usable（原始 + 派生） | 原始 `data/external/haihe_2023_r1_v1/radar/tianjin_2023_flood/<两景S1A_RTC目录>/vv.tif`（各约 15.8 MB）；派生 `outputs/haihe_2023_r1_v1/tianjin_2023_flood/radar_prepared/` | S1 RTC VV；前 2023-07-24T10:13:57Z / 后 2023-08-05T10:13:58Z；EPSG:32650；10 m；2078×2222；有效 4,602,549 像元 |
| 光学 | usable（区域参照） | `outputs/haihe_2023_r1_v1/tianjin_2023_flood/optical_prepared/`；原始 `data/external/haihe_2023_r1_v1/optical/tianjin_2023_flood/`（S2B 20230718、20230817） | S2 L2A R/G/B/NIR 10 m；2078×2222；有效 3,931,678 像元；同样不满足损毁模型分辨率 |
| 航片 | **missing** | — | 同主案例 |
| 正射 | **missing** | — | 同主案例 |
| 建筑 | usable（上下文） | `outputs/haihe_2023_flood_context_v1/tianjin_2023_flood/buildings.gpkg`（2262）；原始 OSM 61431 | OSM ODbL，EPSG:32650；非灾损标签 |
| 路网 | usable（上下文） | `outputs/haihe_2023_flood_context_v1/tianjin_2023_flood/roads.gpkg`（3924）；原始 OSM roads 91666 | 同上，无权威阻断 |
| 救援点 | acquired（未确认） | 原始 `.../osm/geojson/tianjin/tianjin_osm_features_rescue_points.geojson`（129） | 未确认 `point_type`，不能直接用于路线 |
| 可用真值 | **missing** | — | 无人工/权威灾损或洪水范围真值，无独立检查点 |

（以上计数由 `scripts/build_r1_stage4_case_manifest.py` 生成数据清单时从本地文件实测；本地大影像在 `.gitignore` 内，不入 Git。）

## 4 缺口清单与影响（R1 视角）

| 编号 | 缺口 | 影响的验收 / 下游 | 当前处理 |
|---|---|---|---|
| G1 | 无真实项目无人机原始航片（主、备案例都是） | T01 真实 ODM 重建、R1 工作内容第 2 条 | 交付 `inventory_raw_photos`/`prepare_flight_directory` 工具与合成自检；T01 待数据；不把合成图当实拍 |
| G2 | 无同事件真实正射 | R3 正射质检、R2 对象核查、阶段三换装 | 已有阶段三登记/裁切/质检与合成样例；待 R3 交付真实正射后按同一命令登记 |
| G3 | 无独立检查点 | 正射绝对定位精度、底图偏移核查 | 工具与四列模板就绪；RMSE 记 `null/未知`，不得承诺米级 |
| G4 | 无建筑损毁/洪水范围真值 | 模型评估、重点区 damage 分量 | 记为 missing；不用 xBD 标签冒充本地真值 |
| G5 | 救援点未确认、道路无权威阻断状态 | 路线/重点区完整决策 | 只读上下文，不补零、不写已通行；路线决策缺项需 C1 记录 partial |
| G6 | 涿州原始单景 RTC 未留存（仅派生） | 更换配准网格的复跑 | 主案例可用现有派生；需要重配准时切备选天津（原始 S1 可重跑）或重新下载（来源许可同上） |
| G7 | S2 光学 10 m 不满足冻结损毁模型 0.1–1.0 m | C2 自动分级（卫星或跨源） | `prepare_model_inputs` 明确拒绝；继续人工流程，不修改模型白名单绕过 |

## 5 阶段四 R1 已完成的验证（对应 R1 工作内容第 3 条）

| 验证 | 命令/证据 | 结果 |
|---|---|---|
| 航片清点/去重/平铺/清单/重建数核对 | `tests/unit/r1/test_stage4_photos.py`（6 项） | 通过：重复按 sha256 剔除、不可读剔除、同名改 `__2`、`flight.csv` 14 列、`included=true` 行数 == 顶层影像数；GCP 与检查点重合被拒；子目录残留会 warning |
| 两期共同网格与联合有效掩膜 | `tests/unit/r1/test_stage4_prepare_pair.py`（6 项） | 通过：同网格、CRS 不一致可重投影、NoData 块剔除、无交集/无共同有效/缺 CRS/网格不自洽被拒 |
| 模型输入规格校验 | `tests/unit/r1/test_stage4_model_inputs.py`（3 项 + 7 子用例） | 通过：波段按 spec 重排、缺带/超分辨率/UAV 来源/缺灾前/时相倒置/ NaN 归一化被拒；未应用归一化并如实记录 |
| 真实天津 S1 双时相 `prepare_pair` | `docs/stage4/r1_delivery/03_evidence/prepare_pair_tianjin/preparation.json` | 有效 4,602,549 / 4,617,316（0.996802），与前期 `radar_prepared` 的 valid 计数一致；约 1.1 s |
| 真实涿州 S2 10 m 送冻结模型规格 | `docs/stage4/r1_delivery/03_evidence/model_inputs/model_inputs_zhuozhou_s2_rejection.json` | 正确拒绝：`INPUT_INVALID`（10 m 超出 0.1–1.0 m） |
| 同名点配准检查（合成演示） | `docs/stage4/r1_delivery/03_evidence/registration_demo/` | 6 点中 5 点可判读（1 点落在 NoData 带 → 无法判读），RMSE 0.173 m / max 0.224 m；**仅工具自检，非真实精度** |

## 6 复跑方式（项目根目录，激活 `.venv` 或设置 `PYTHONPATH=src`）

```bash
# 1) 单元测试（R1 全部 32 项，其中阶段四新增 20 项）
python -m pytest tests/unit/r1 -q

# 2) 主/备案例数据清单 + 范围图（读取本机已取得的数据）
python scripts/build_r1_stage4_case_manifest.py

# 3) 航片清点/平铺（真实航片到位后；空目录或全损坏会明确报错）
python scripts/prepare_stage4_flight.py --source-dir <原始航片目录> --output-dir outputs/<event>/stage4/<run>/flight \
  --event-id <event> --study-area-id <area> --source "<提供方/采集说明>" --license-id <license> \
  --positioning-source RTK --captured-at 2026-01-15T02:30:00Z --gcp gcp_list.txt --checkpoints checkpoints.csv

# 4) 登记/裁切已有正射（阶段三 R1 已交付，本轮回归）
python scripts/register_stage3_ortho.py --help

# 5) 同名点配准检查（需独立检查点；无检查点时不得伪造）
python scripts/stage4_registration_check.py --ortho <ortho.tif> --asset-id <id> \
  --checkpoints checkpoints.csv --target-crs EPSG:32650 --output-dir <out> [--gcp gcp_list.txt]

# 6) prepare_pair / prepare_model_inputs 的调用见 docs/stage4/r1_delivery/01_docs/R1_STAGE4_HANDOFF.md 与测试
```

## 7 下游复核点

- R2 随机复读：时相（前后日期）、坐标（EPSG:32650）、有效区（`valid_mask.tif` / `ortho_valid_extent.geojson`）、
  对象编号（`source_id`/`building_id`/`edge_id`）；至少核对 5 个分散稳定点——当前无独立点，**记为未完成项 G3**。
- R3：核对原片清点数、实际重建数与剔除原因——当前无真实原片，**记为未完成项 G1**；工具已能给出
  `image_count/readable_count/unique_image_count/included_count/reconstruction_top_level_images` 对照。
- 退回条件（任一即拒）：无坐标、无交集、来源不明、定位伪造（GCP 冒充检查点/合成标成实拍）、用无效区冒充可靠覆盖。
