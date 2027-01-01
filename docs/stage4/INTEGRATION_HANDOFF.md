# 第四阶段整合预验收与 R2、C2 接入清单

**交付基线为 integration/stage4，程序提交 adbcecc。** 本批用于联调和分项验收。R2 的独立标注与 C2 的新模型尚未签认，现有模型继续保留。请在个人功能分支提交增量，PR 目标选本分支，附函数回执、复跑命令、输入版本及已知限制，由直接下游和 C1 复核后合并。

[项目首页](../../README.md) · [v1.1 任务书](../STAGE4_TEAM_ACCEPTANCE.md) · [逐函数签名、参数和数据流](interfaces.md) · [回执与实验表](templates/) · [本机验收](LOCAL_ACCEPTANCE.md)

## 已整合范围

|岗位及提交|已接入|还需复核|
|---|---|---|
|R1 a9c1f3b|资产登记、配准、航片清点、输入适配|真实案例的有效区及来源标记|
|R2 沿用既有接口|模板、导入、质检与对象关联|本阶段真实证据、独立真值、误差报告|
|R3 50f91c3|公开实拍 ODM 重建、覆盖与精度、路线及前后对照|限定区自测通过，整幅和高程未通过，待异机复现|
|C1 cd55ae8|任务校验、工作流、批次清单|确认本分支新增的可选 check_points_path 配置|
|C2 4307669|数据检查、训练与评估框架、打包及推理接口|训练结果、独立评估、新版权重与验收样例|
|C3 004f3df|任务提交、历史批次、地图、查询和导出|结合新增实拍验收页复核提示与下载|

实拍和模拟使用不同事件。奥地利样本只验证正射定位，未采集本地灾损标签。合成案例验证道路变更，不能用作灾区精度或救援时效证据。R2 与 C2 的工作可以并行，正式端到端评估须共同冻结真值与测试范围。

## R2　独立判读、参考范围与道路证据

分支 `feature/r2-stage4-review`，沿用 `remote_image.modules.flood.interfaces` 的 R2-01 至 R2-07。建议把说明、脱敏清单与复核结论放在 `docs/stage4/r2_delivery/`，测试放在 `tests/unit/r2/`。

|待交内容|操作和验收|
|---|---|
|水体核验|使用 evaluate_flood_thresholds 和 run_flood_baseline。固定同一时相可比范围、有效区及永久水体处理，交 IoU、精确率、召回率、F1。缺参考范围时标为未知。|
|首轮 18 个对象|提交独立初判和不能判断的原因，先看影像再看预测，分歧由第二人复核。用 check_damage_geography 记录错位、遮挡等问题，非建筑和粘连另记 errors.csv。18 条只作诊断。|
|独立评估区交 C2|提交未用于训练和调参的完整区域边界、事件和样本编号、建筑轮廓、四级标签、忽略区、标注规则、版本及校验值。包括模型漏掉的建筑。与 C2 联合核查事件和空间隔离，冻结后再评分。|
|人工核查交 R3|保留抽样清单、原始模板和同名清单，交 review_qa.json、review_result.gpkg、road_state_updates.gpkg 与《人工复核与误差分析》。真实成果受控交接，仓库提交脱敏摘要和获取说明。|

### 网页与接口顺序

1. 复制 [无人机任务配置](../../configs/c1-stage4-uav.example.json)。选择 uav_review，核对 event_id、study_area_id、正射 asset_id、目标米制 CRS 与带时区的 as_of。配置已登记的 ortho_asset_path、assets_path、area_path、buildings_path。需要道路时加 roads_path 和 rescue_points_path，使用 R3 的路段编号。仅有影像时维持只读。
2. 首轮 review_path 设为 null。create_review_layer 生成模板。默认抽 min(180,N) 栋、最多 200 栋，默认 30 条道路、最多 50 条，不足取实际数量。使用程序生成的 [15 列字段](templates/R2-核查字段.csv)，保留 object_id、证据、复核人代号、时间和有效期。review_status 仅用 pending、reviewed、cannot_determine。
3. 将填好的 review.csv 与 review.manifest.json 放在同一目录。改用新 run_id，review_path 指向 CSV。ingest_review → qa_review → join_uav_review 返回 ReviewResult，由 C1 交 R3。清单的事件、区域或正射编号不符时退回。禁止把合成模板用于真实影像。
4. 仅已判读、确认、有效且有证据的 open 或 blocked 可变更路况。测试跨事件、过期、缺证据、未核查和唯一通道阻断。有效更新可追溯，原路网不被覆盖，确认阻断边穿越为零。

按 v1.1，首轮初判节点为 2026-12-31，真值范围、抽样和核查报告节点为 2027-01-15。请在回执区分已交、待补和无法判定。

## C2　新模型、独立评估与可复现推理

分支 `feature/c2-stage4-eval`。沿用 `remote_image.modules.damage.interfaces` 和 `remote_image.modules.damage.stage4.evaluate_end_to_end` 的 C2-01 至 C2-08。已有 [冻结基线](../c2/stage4_baseline_freeze.json) 与 [阶段记录](../c2/stage4_pre1231_status.md)。现有训练脚本与作业模板不作为新模型完成证明。

1. **训练与对照**　接收 R2 独立标注，固定 split_strategy、事件、空间范围和标签映射。提交 build_dataset 检查记录，train_model 使用同样的样本、种子、轮次和预算，对照原模型、类别加权、平衡采样。填写 [实验对照表](templates/C2-实验对照.csv)。阈值和选模只使用验证集。
2. **评估与目标**　evaluate_model 单列定位和给定真实轮廓分级。按事件输出各类样本量、精确率、召回率、F1、混淆矩阵、未分类率和典型错例。定位基线 F1 约 0.7564，给定轮廓四类宏 F1 基线约 0.4006，目标 ≥ 0.60。轻度与重度 F1 均需超过冻结值，精确数值见基线文件。分类准确率 83.25% 不能替代宏 F1。
3. **端到端**　evaluate_end_to_end 对完整独立区域按 IoU ≥ 0.50 一对一匹配。未匹配预测计误检，遗漏真值计漏检，正确分级还须类别一致。交计数、分母、匹配表、漏检和失败原因。未达标时记录负结果，性能退化交 R3 决定是否保留旧版。
4. **模型交付**　package_model 输出独立版本的 ModelManifest。把清单放在 models/manifests/，评估和方法说明放在 docs/c2/，权重用 Release 或受控存储交付，附下载方式、字节数和 SHA-256。记录模型名、版本、类别顺序、输入时相和波段、像元尺寸、归一化、推理参数、依赖版本、CPU/GPU 要求和固定样例预期结果。不要覆盖旧清单。
5. **运行验收**　C1 在验收机校验权重后以 satellite_pair 传 pre_event_id、post_satellite_id 和 model_manifest_path，调用 predict，核对 DamageResult、事件、逐栋编号、等级、置信度及模型版本。已有结果可经 damage_result_path 导入，单独注明来源。C3 核对图例，R2 回查错分与漏检。
6. **跨源限制**　普通 uav_review 不调用模型。只有经独立跨源评估的版本才可在 cross_sensor_eval 中显式开启 allow_cross_sensor_inference。必须提供配准的灾前卫星与灾后正射、冻结测试报告、空间隔离检查及适用范围。check_applicability 通过后才调用 predict_uav。缺验证、未授权、未知或不适用时，预测调用次数必须为零。仅有 xBD 测试指标不能批准无人机推理。

按 v1.1，2027-01-15 交基线和《模型方法》，2027-02-10 交最优模型、对照结果及可复现样例。

## 合并前自测

在仓库根目录完成环境配置后运行。随 PR 附运行结果和回执，写明尚未执行的真实数据测试。不得将真实影像、个人证据、权重、运行输出或本机绝对路径提交 Git。

~~~powershell
$env:PYTHONPATH = "src;."
.venv/Scripts/python.exe -m pytest tests/unit/r2 tests/unit/r3 tests/unit/c2 tests/unit/c3/test_stage4.py tests/integration/test_c1_stage4.py -q
.venv/Scripts/python.exe scripts/generate_contract_schemas.py --check
~~~

团队联调按 [T01 至 T07](interfaces.md) 逐项签认。自动化测试通过只代表已覆盖的流程通过。
