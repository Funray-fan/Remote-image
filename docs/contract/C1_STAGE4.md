# C1 第四阶段：无卫星入口、流程编排与复现

本实现基于 `integration/stage3`，不修改 `core/contracts.py`、`Stage` 枚举或 `schemas/v2`。它新增 workflow 层的 `Stage4Config`，将第四阶段作为项目迭代模式，而非非法扩展三阶段枚举。

## 函数入口

- `remote_image.workflows.stage4.load_stage4_config(path, project_root) -> Stage4Config`
- `remote_image.workflows.stage4.run_stage4(config) -> PipelineRunResult`
- `remote_image.workflows.stage4.assemble_decision(routes, priority, road_network, rescue_points, output_dir) -> DecisionResult`
- 复用 `remote_image.workflows.stage3.write_run_summary(result, output_path)` 写 `summary.json`

```powershell
$env:PYTHONPATH = "src;."
python -m remote_image.workflows.stage4 --config configs/c1-stage4-uav.example.json --project-root .
```

## 配置校验

`stage4_request.json` 必须完整包含下发包的 22 个字段。C1 在创建输出目录前检查：

- `config_version` 固定为 `stage4-proposal-1.1`；
- `mode` 只能是 `satellite_pair`、`uav_review`、`cross_sensor_eval`；
- ID 只允许字母、数字、短横线和下划线，`target_crs` 只允许受控字符；
- `as_of` 必须含时区，`allow_cross_sensor_inference` 必须是布尔值；
- 所有文件路径必须相对项目根目录、存在且不能通过 `..` 或盘符逃出项目；
- 资产台账 `event_id` 与任务一致，资产 ID 唯一，状态为 `usable`；
- 正射资产与台账中的路径、CRS、时相和替代标记一致；
- `uav_review` 的原片请求与已有正射资产必须二选一；
- 原片重建的输出目录必须位于本次 `outputs/{event_id}/stage4/{run_id}/` 内。

`satellite_pair` 还要求灾前/灾后资产均为卫星来源、时相次序正确，并在运行时检查 CRS、宽高和仿射变换网格一致。普通无定位图片不会进入该模式。

## 三种运行模式

### `uav_review`

1. 接收已登记正射 JSON，或调用 `build_orthomosaic` 后用 `register_stage3_ortho` 登记原片重建结果；
2. 运行 `check_orthomosaic`；第四阶段已提供 `measure_aoi_coverage` 时额外检查研究区内有效覆盖；
3. 无人工核查表时只生成 `review_template.csv` 和 manifest，状态为 `partial`，不生成结论；
4. 有核查表时读取单一 `reviewer_id`，依次调用 `ingest_review`、`qa_review`、`join_uav_review`；
5. 同时具备核查结果、有效路网和救援点时，生成 before、应用道路更新、生成 after，并调用第四阶段 `compare_decisions`；
6. 不要求灾后卫星、模型权重或 `DamageResult`。

### `cross_sensor_eval`

人工核查路径与 `uav_review` 相同。自动推理必须同时满足：

- `allow_cross_sensor_inference=true`；
- 有已登记的灾前卫星资产和灾后正射；
- 有模型清单及其通过的冻结测试 `EvaluationReport`；
- `check_applicability` 返回 `applicable`。

任一条件不满足时预测器调用次数为零，流程继续人工核查并记录降级原因。

### `satellite_pair`

先验证卫星双时相来源、时相、CRS 和像元网格。优先读取显式提供的同事件 `DamageResult`；没有时仅在提供模型清单的情况下调用 C2 `predict`。缺少模型或模型暂未实现时保留 `partial` 和明确警告。返回值中的 `stage` 记为 `stage2`，另外两种模式记为 `stage3`，不向 `Stage` 添加新值。

## 输出清单

每次运行的独立目录为 `outputs/{event_id}/stage4/{run_id}/`，已存在时拒绝覆盖。主要产出：

- `summary.json`：严格符合 v2 `PipelineRunResult`；
- `run_manifest.json`：模式、步骤状态、耗时、参数、输入 SHA-256、产物与错误；
- `run.log`：运行失败时可定位的机器可读日志；
- `orthomosaic_asset.json`、`ortho_quality.json` 和可选 `ortho_coverage.json`；
- `review_template.csv`，或 `review/review_result.gpkg`、`review_qa.json`；
- 若输入核查目录已有实时 `review_comparison.json`，作为 `review_comparison.original` 保留，不改名替代标准比较；
- `before/decision_result.json`、`after/decision_result.json`、`effective_road_states.gpkg`；
- `decision_comparison.json` 与 `layer_manifest.json`。

`summary.json` 保留 `PipelineRunResult` 的固定结构；第四阶段扩展信息写在 `run_manifest.json`，由 `reports.run_manifest` 引用，不破坏 C3 和既有 schema。

原片模式结构示例见 `configs/c1-stage4-raw.example.json`。该配置只用于校验字段与路径；仓库不提交真实航片。实际运行需要 R3 配置受控 ODM 引擎，或把已有 ODM 导出放到 `image_directory/odm_orthophoto/odm_orthophoto.tif`。

## 降级与限制

- 只有图像和建筑底图时可生成模板，不能生成确认结论。
- 有核查结果但没有路网或救援点时只交建筑/道路核查，不生成路线。
- 道路状态无有效更新时 after 保持原状态，不宣称更新收益。
- 当前集成分支还没有 R3 的 `measure_aoi_coverage` 或 `compare_decisions` 时，C1 不计算替代分数；流程保留已有产物并标为 `partial`。
- 第四阶段合成 fixture 只验证配置、门禁和流程，不代表真实正射、人工判读、模型精度或救援效果。

## 测试

```powershell
$env:PYTHONPATH = "src;."
python -m unittest tests.integration.test_c1_stage4 -v
```

测试覆盖配置字段、路径穿越、模式互斥、无卫星模板路径、跨源未授权零调用、完整 before/after 比较清单和 `assemble_decision`。
