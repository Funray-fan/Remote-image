# C1 第三阶段：正射核查与救援决策编排

此版本将 C1 阶段三编排接入 `integration/stage2`，采用现有 v2.0 公共契约。业务步骤由各模块的 callable 提供，C1 负责顺序、接口校验、交接文件与摘要。

## 公共入口

```python
from remote_image.workflows.stage3 import (
    load_stage3_config,
    run_stage3,
    write_run_summary,
)

config = load_stage3_config("configs/c1-stage3.example.json")
result = run_stage3(config)
write_run_summary(result, "outputs/event/stage3/summary.json")
```

兼容入口位于 `remote_image.core.interfaces.run_stage3` 和 `write_run_summary`。CLI 命令：

```powershell
$env:PYTHONPATH = "src;."
python -m remote_image.workflows.stage3 --config configs/c1-stage3.example.json
```

## 固定顺序

`run_stage3(config)` 按以下顺序执行，任一必需步骤失败即停止后续步骤：

1. `orthophoto`：登记已有正射或接收离线摄影测量结果，返回 `OrthophotoHandoff` 和 `OrthomosaicQualityReport`；
2. `review`：导入人工核查模板、结果和 QA，返回 `ReviewResult`；
3. `before_decision`：在未应用本次核查更新时产生 before `DecisionResult`；
4. `road_state_update`：应用人工核查中的有效道路状态，返回 `RoadStateUpdateResult`；
5. `after_decision`：使用同一事件、端点和参数产生 after `DecisionResult`；
6. `comparison`：返回 `DecisionComparison`，要求 `inputs_and_parameters_match=true`；
7. `map`：可选，返回与同事件匹配的 `LayerManifest`。

正射步骤要求 `asset.path` 和 `quality_report` 同时存在。若并非无人机/公开正射，必须显式设置 `RasterAsset.is_substitute=true`，并保留精度未知或替代来源警告。

## PipelineConfig 约定

`module_configs` 的键只能是上述固定角色。每个角色包含：

```json
{
  "callable": "remote_image.modules.<owner>.<module>:<function>",
  "kwargs": {"review": "$step.review.artifacts.review_result"},
  "enabled": true
}
```

- 必需角色不能禁用或缺失；`map` 可省略。
- callable 只允许指向 `remote_image.` 包内函数，不接受任意 Python 路径。
- `$config.*` 引用 PipelineConfig 字段，`$run.output_dir` 引用本次 Stage 3 输出目录，`$step.<name>` 或 `$step.<name>.<field>` 引用前序结果；引用必须占满整个字符串值，不做字符串拼接。
- 配置、研究区边界和资产清单路径按项目根目录解析，不写入个人绝对路径。

## 输出与摘要

输出目录为 `outputs/<event_id>/stage3/`。C1 至少写出：

- `summary.json`：严格符合 `PipelineRunResult` v2 schema；
- `run_report.json`：步骤顺序、耗时、错误和警告；
- `orthomosaic_asset.json`、`review_result.json`、`before_decision.json`、`after_decision.json`：地图使用的 v2 资产与结果描述，保留源模块文件；
- `decision_comparison.json`：序列化后的 `DecisionComparison`；
- `ortho_quality.json`、`road_state_report.json`：将模块质量报告落到运行目录；
- `layer_manifest.json`：`map` 步骤启用时由 C1 序列化。

模块产物通过 `artifacts` 和 `reports` 统一登记。C1 写出的清单与结果描述均按项目根目录解析路径。路线结果等业务模块自己写出的描述按该描述所在目录解析。网页的本地模式从项目目录读取文件。

运行状态含义：

- `success`：所有必需步骤通过且无警告；
- `partial`：流程通过，但存在合成样例、替代影像、定位未知或业务限制等警告；
- `failed`：某个步骤失败，后续步骤不再执行；仍写出失败摘要供下游诊断。

## 交接检查

C1 在阶段边界检查：

- 正射来源、质量报告状态和 artifact 文件存在；
- `ReviewResult` 事件/研究区、`review_result` 和 `review_qa`，以及 QA 报告状态；
- before/after `DecisionResult` 的 `routes`、`priority_areas` 和事件/研究区；
- 道路状态更新报告、有效状态文件和变更文件；
- `DecisionComparison.inputs_and_parameters_match` 必须为 true；
- 可选 `LayerManifest` 的事件和图层文件。

空间拓扑、道路阻断规则、路线最优性、1 km 重点区评分和科学效果仍由 R2/R3 负责，C1 不替代这些业务验收。

## 合成验收

`configs/c1-stage3.example.json` 使用阶段二合成 RGB GeoTIFF 作为替代影像，核查、路线和评分采用预设 GeoJSON。示例输出 `partial`，用于接口、地图和流程验收。真实案例的效果验收需要实地数据及各业务模块产物。

```powershell
$env:PYTHONPATH = "src;."
python -m unittest tests.integration.test_c1_stage3 -v
python -m remote_image.workflows.stage3 --config configs/c1-stage3.example.json
```
