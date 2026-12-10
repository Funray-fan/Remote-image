# C3 阶段三地图

在 Streamlit 侧栏选择「阶段三 · 核查与救援」。默认案例运行 C1 合成编排，复用阶段二的合成 RGB 栅格作为替代影像。打开「核查前」和「核查后」可查看候选路线、重点区域、路网、救援点和人工核查证据。地图点击与要素 ID 查询均可查看属性。

- 查询 `road:edge-b` 可查看确认阻断的核查记录。切换到核查后可查看已更新的道路状态，以及路线 `candidate-1` 的受阻边和成本。
- 查询 `building:B-1`、`building:B-2`、`building:B-3` 可分别查看无法判定、过期和未核查。有效期优先按道路更新报告中的 `as_of` 判定，其次按决策参数、核查后决策的生成时间。
- `base → target` 在不可达清单中显示。重点区 `r0-c0` 显示缺失的人口和灾损分项、分数理由及实际权重。
- 页尾可下载当前快照摘要、核查前后对照和运行清单。

## 加载 C1 本地运行结果

选择「本地运行结果」，填写 `outputs/stage3_synthetic/stage3/summary.json` 或其他阶段三运行清单。C1 生成的清单和交接描述使用项目根目录作为相对路径基准。早期 C3 演示清单使用各自 JSON 所在目录。网页允许读取当前项目目录内的文件，代码入口 `load_stage3_case(run_path, allowed_root)` 可指定项目根目录。

| 运行清单位置 | C3 读取内容 |
| --- | --- |
| `artifacts.layer_manifest`（可选） | v2 `LayerManifest`。包含路网、救援点和其他上下文图层。GeoPackage 的上下文图层可用 `style.source_layer` 指定表名。 |
| `artifacts.road_state_update.effective_road_states` | 核查后道路状态。清单可用图层 ID `effective_road_states` 提供样式。 |
| `artifacts.orthomosaic_asset` | v2 `RasterAsset`，包含 GeoTIFF 路径、来源类型、替代标记和质量说明。 |
| `artifacts.review_result` | v2 `ReviewResult`，其中 `artifacts.review_result` 或 `artifacts.review_layer` 指向建筑和道路核查要素。 |
| `artifacts.decision_comparison` | v2 `DecisionComparison`。前后快照引用各自的 `DecisionResult`，后者引用 `routes`、`priority_areas` 和可选的 `summary`、`route_result`。 |
| `DecisionResult.artifacts.route_result`（可选） | v2 `RouteResult`，提供成本模式、待核实路线数和不可达端点对。也可由快照摘要提供这些字段。 |
| `reports.orthophoto_quality`、`reports.review_qa`、`reports.road_state_update.report`、`reports.network_report` | 可查看的正射、人工核查、道路状态更新和路网质量报告。 |

矢量支持 GeoPackage 和 EPSG:4326 GeoJSON。GeoPackage 中的 `blocked_edge_ids`、`unknown_edge_ids`、`score_components`、`coverage` 和 `weights_used` 可用 JSON 文本存储。路线与重点区查询使用 `route_id` 和 `area_id`，人工核查使用 `object_type:object_id`，同一快照的图层和查询按事件隔离。

## 复跑与验收边界

```powershell
$env:PYTHONPATH="$PWD/src;$PWD"
python -m remote_image.workflows.stage3 --config configs/c1-stage3.example.json
python -m pytest tests/integration/test_c1_stage3.py tests/unit/c3/test_stage3.py -q
python -m streamlit run app/main.py
```

合成案例的核查记录、道路状态、路线和分数均为预设值。真实案例验收需要登记实际正射、导入人工核查并接入 R3 路网、路线和重点区计算。样例运行未执行无人机自动推理。
