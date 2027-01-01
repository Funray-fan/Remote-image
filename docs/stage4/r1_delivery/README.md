# R1 阶段四交付物（按类归档）

本目录是**第四阶段任务书 v1.1、R1 岗位**可上传部分的分类归档。
分支 `feature/r1-stage4-data`，基线 `integration/stage3` @`46e0fb6`；机器契约 v2 未改动。

> 代码不在本目录重复存放，仍在仓库正式位置（见下表“代码”行）。
> 原始大影像、`outputs/` 运行产物、`.venv` 等按仓库规则不入 Git。

## 目录分类

| 分类 | 位置 | 内容 |
|---|---|---|
| 01 文档 | `01_docs/` | `R1_STAGE4_HANDOFF.md`（函数状态、参数、错误码、测试、证据、限制）；`R1_STAGE4_CASES.md`（《研究区与数据来源》初稿：主备案例、许可、缺口、复跑）；`figures/r1_stage4/zhuozhou_scope.png`、`tianjin_scope.png` 范围图 |
| 02 数据清单 | `02_data_manifest/r1_stage4_case_data.json` | 主案例涿州、备选天津，八类数据（雷达、光学、航片、正射、建筑、路网、救援点、真值）的来源/许可/状态/路径/限制/展示范围；生成脚本 `scripts/build_r1_stage4_case_manifest.py` |
| 03 实测证据 | `03_evidence/` | `prepare_pair_tianjin/`（真实天津 S1 前后时相 → 有效 4,602,549 / 4,617,316 = 0.996802）；`model_inputs/`（真实涿州 S2 10 m 对冻结模型规格被拒 `INPUT_INVALID` 的记录）；`registration_demo/`（**合成点**配准工具自检 JSON/PNG/CSV，非真实精度证据）；见 `03_evidence/README.md` |
| 04 验收回执 | `04_receipts/` | `r1_function_receipt.csv`（按模板填写的 R1-01..R1-05：提交号/测试编号/复跑命令/实测证据/结论）；`r1_team_receipt.csv`（全员验收回执 R1 行，含遗留问题 G1–G7） |
| 05 测试报告 | `05_reports/` | `pytest-r1.txt`（R1：32 passed / 7 subtests，阶段四新增 20 项）；`pytest-full.txt`（全量：259 passed / 5 skipped / 2 failed——因项目 `.venv` 缺 `networkx`；缺 `torch` 的 C2 用例已排除收集）；`environment.txt` |

## 代码（仓库正式位置，不在此复制）

| 分类 | 路径（相对仓库根） |
|---|---|
| R1-01 航片清点/平铺/清单/核对 | `src/remote_image/modules/data/photos.py`；`ortho.inventory_raw_photos` 委托保留契约路径；CLI `scripts/prepare_stage4_flight.py` |
| R1-02 / R1-03 正射登记/裁切/质检 | `src/remote_image/modules/data/ortho.py`（阶段三既有实现，回归）；CLI `scripts/register_stage3_ortho.py` |
| R1-04 `prepare_pair` | `src/remote_image/modules/data/preparation.py`（`interfaces.prepare_pair` 已绑定） |
| R1-05 `prepare_model_inputs` | `src/remote_image/modules/data/model_inputs.py`（`interfaces.prepare_model_inputs` 已绑定） |
| 同名点配准检查 | `src/remote_image/modules/data/registration.py`；CLI `scripts/stage4_registration_check.py` |
| 测试（阶段四新增 20 项） | `tests/unit/r1/test_stage4_photos.py`(6)、`test_stage4_prepare_pair.py`(6)、`test_stage4_model_inputs.py`(3+7 子用例)、`test_stage4_registration.py`(5)；阶段三四回归 `test_stage3_ortho.py`(11) |
| 模块说明 | `src/remote_image/modules/data/README.md` |
| 案例清单/范围图生成脚本 | `scripts/build_r1_stage4_case_manifest.py` |

## 未上传（按仓库规则/体量）

| 内容 | 原因 |
|---|---|
| 本机 `data/external/haihe_2023_r1_v1`（约 502 MB）、`outputs/haihe_2023_r1_v1`（216 MB）、`outputs/haihe_2023_flood_context_v1`（88 MB） | 原始/外部大影像与本地派生不入 Git；清单记录来源/许可/路径 |
| 本机 `outputs/r1_stage4_demo/` 的运行产物（`prepare_pair_tianjin` 的 TIFF 等） | outputs 不入 Git；小型报告已复制到 `03_evidence/` |
| 桌面完整交付包（含重生成的大体积补丁、完整日志等） | 本地归档；仓库内可用 `git` 历史/本目录获取等价内容 |

## 工作现状（不虚报）

- R1-01..R1-05 均有实现或回归通过；R1 单元测试 32 passed / 7 subtests。
- 真实天津 S1 `prepare_pair` 冒烟通过；真实涿州 S2 10 m 对冻结模型规格被正确拒绝。
- **无真实无人机航片、无真实正射、无独立检查点、无同事件损毁真值**（缺口 G1–G7，详见
  `01_docs/R1_STAGE4_CASES.md` §4 与 `04_receipts/r1_team_receipt.csv`）；合成样例只验证流程。
- 复核人/结论留空待下游（R2/R3/C1/C2）签认。

## 复跑

```powershell
$py = "D:\Projects\Remote-image\.venv\Scripts\python.exe"
$env:PYTHONPATH = (Get-Location).Path + "\src"     # 在仓库根执行
& $py -m pytest tests/unit/r1 -q
& $py scripts\build_r1_stage4_case_manifest.py
```

补丁（在基线 `integration/stage3` @`46e0fb6` 上 `git am`）与完整桌面交付包见本地
`C:\Users\Lenovo\Desktop\R1_阶段四完整工作结果`。
