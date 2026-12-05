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

## C2 交付与接入状态

C2 分支 `feature/c2-stage2-runtime-final` 的 `0634f93` 已整合。仓库具备双时相 ResNet50 U-Net 定位、建筑裁剪分层分类器，以及推理、打包和评估工具。参见 [C2 模型卡](c2/model_card_v1.md)和[独立测试报告](c2/evaluation_v1.json)。报告记录定位 F1 为 0.7564、建筑分类准确率为 0.8325、四类 Macro F1 为 0.4006。其中分类使用真值建筑轮廓。

C2 随代码提供的是 [模型清单草案](../configs/c2/model_manifest.draft.json)，权重哈希为空。权重需要从团队受控存储获取。现有 C2 滑窗推理工具接收像素分类回调并输出 v1 格式，C1 运行时需要公共 v2 `DamageModel`。接入最终模型时，需要按最终 checkpoint 的格式加载定位和分层分类模型，并由加载器返回符合 v2 的适配器。适配器须交付逐建筑分类、切片索引、模型版本与输入资产信息，供 C1 和下游检查。

## 真实数据与模型到位后的接入顺序

1. **R1** 提供验收签收的灾前后光学影像、事件标识、研究区和地理参考，以数据清单记录来源与许可。[当前 xBD 筛查记录](https://github.com/Funray-fan/Remote-image/blob/docs/r1-public-handoff-20261115/docs/data/R1_PUBLIC_HANDOFF.md)仍处于质量暂缓状态。
2. **C2** 交付 v2 `ModelManifest`、权重、加载器、冻结的带标签推理样例和独立评估。权重放在本地 `models/<model_name>/<version>/` 或由团队共享存储同步，清单记录路径和 SHA-256。按 [C1 模型接入说明](contract/C1_STAGE2.md)注册加载器并运行推理，保存 `damage_result.json` 和所引用的逐建筑结果。
3. **R2、R3** 用该事件的结果和背景图层分别生成 `spatial_qa.json` 和 `context_qa.json`。报告、清单及结果留在本地 `outputs/`。
4. **C3** 选择「本地推理结果」，填写逐建筑结果和质检报告路径。可附同一事件、同一研究区的光学影像、背景图层和通过覆盖检查的洪水图层。独立事件分别展示。
