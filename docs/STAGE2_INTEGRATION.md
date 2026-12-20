# 第一、二阶段整合与交接

同一 Streamlit 网页提供阶段一洪水基线和阶段二建筑灾损。阶段二的「C1 合成联调」会加载合成模型包、生成逐建筑样例，执行 R2 空间质检和 R3 背景复核，再在 C3 地图中展示。同一次运行的报告写入 `outputs/c3_stage2_synthetic/<run_id>/`。合成数据仅用于工程验收。

从仓库根目录运行：

```powershell
python -m pip install -e ".[dev,r2,gis,ui]"
python -X utf8 -m streamlit run app/main.py
python -X utf8 -m pytest tests --ignore=tests/fixtures -q
python scripts/generate_contract_schemas.py --check
```

也可以在已配置的 Windows 环境运行 `scripts/start-local.ps1`。在网页选择「阶段二 · 建筑灾损」→「C1 合成联调」→「运行 C1、R2、R3、C3 合成联调」。默认可看到 6 栋合成建筑，置信度阈值设为 0.90 时显示 2 栋。R2 应为 pass。R3 会因缺人口图层、观测日期未知而显示 warning，建筑和道路的研究区相交检查应通过。

阶段二页面的「C2 已训练模型包检查」可检查本地权重 SHA-256、模型身份、CPU 严格加载及 64×64 合成张量输出。下载 [模型 Release](https://github.com/Funray-fan/Remote-image/releases/tag/c2-model-v1-20261208) 的 `model.pt` 到下文记录的位置后点击检查。运行该项需要 PyTorch，环境参考 C2 的交付说明。Windows 启动脚本使用顺序 MKL 和单线程 OpenMP，避免当前 Anaconda 环境加载 PyTorch 时出现 OpenMP 运行库冲突。

## C2 交付与接入状态

2026-12-07 已整合 [C2 PR #9](https://github.com/Funray-fan/Remote-image/pull/9) 的 `2373961`。2026-12-08 已从 [C2 Release](https://github.com/Funray-fan/Remote-image/releases/tag/c2-model-v1-20261208) 下载 220,291,694 字节权重到 `models/damage-two-stage-hierarchical-r50/v1/model.pt`，SHA-256 与清单一致。两个模型在本机 CPU 严格加载通过，并用 64×64 合成张量完成前向运算，输出尺寸符合结构约定。真实影像端到端结果仍待固定样例和运行时适配器验证。参见 [加载说明](c2/model_loading.md)和[环境记录](c2/inference_environment.md)。

| 验收项 | 结果 |
| --- | --- |
| 模型清单 | [交付清单](../models/manifests/damage-two-stage-hierarchical-r50-v1.json)可由 C2 工具解析，含 SHA-256。采用 C2 草案格式，类映射与聚合字段等尚不符合 C1 公共 v2 schema。 |
| 推理与空间衔接 | C2 加载器返回两个 PyTorch 模型，现有滑窗工具输出 v1 格式。仍需 v2 `DamageModel.predict()` 串接同网格灾前后 GeoTIFF、带稳定 ID 的建筑轮廓、逐建筑结果、切片索引和元数据。 |
| 真实固定样例 | 尚缺一组已签收的同事件 GeoTIFF 和建筑轮廓及对应预期输出。 |
| 分类效果 | [C2 评估记录](c2/evaluation_v2.json)记录定位 F1 为 0.7564、建筑分类准确率为 0.8325、四类 Macro F1 为 0.4006，低于 0.60 目标。轻损和重损 F1 分别为 0.0005 和 0.0981。分类使用真值建筑轮廓，定位与分类分开评价。该记录还需补齐公共 v2 评估 schema 的 `checks` 和 `artifacts`。 |

阶段三可以先开展正射影像接入、人工核查流程、路网质检和同一组端点的路线前后对比，可用阶段一数据或明确标记的合成数据验证工程流程。若阶段三验收使用模型灾损结果来确定重点区，则需先补齐阶段二真实推理和质检，并保留模型误差与人工核查记录。参见 [阶段三出口清单](contract/STAGE_EXIT_CHECKLIST.md#阶段三-无人机核查与救援分析)。

当前网页可运行和查看阶段三合成样例，命令行与网页消费同一格式的运行清单。复跑方法见 [阶段三地图说明](c3/stage3.md)。

## 真实数据与模型到位后的接入顺序

1. **R1** 提供验收签收的灾前后光学影像、事件标识、研究区和地理参考，以数据清单记录来源与许可。[当前 xBD 筛查记录](https://github.com/Funray-fan/Remote-image/blob/docs/r1-public-handoff-20261115/docs/data/R1_PUBLIC_HANDOFF.md)仍处于质量暂缓状态。
2. **C2** 交付 v2 `ModelManifest`、权重、加载器、冻结的带标签推理样例和独立评估。权重放在本地 `models/<model_name>/<version>/` 或由团队共享存储同步，清单记录路径和 SHA-256。按 [C1 模型接入说明](contract/C1_STAGE2.md)注册加载器并运行推理，保存 `damage_result.json` 和所引用的逐建筑结果。
3. **R2、R3** 用该事件的结果和背景图层分别生成 `spatial_qa.json` 和 `context_qa.json`。报告、清单及结果留在本地 `outputs/`。
4. **C3** 选择「本地推理结果」，填写逐建筑结果和质检报告路径。可附同一事件、同一研究区的光学影像、背景图层和通过覆盖检查的洪水图层。独立事件分别展示。
