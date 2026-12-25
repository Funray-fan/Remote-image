# 第四阶段函数、参数与数据流 v1.1

[返回任务书](../STAGE4_TEAM_ACCEPTANCE.md) · [配置与表格](templates/)

模块路径除 app 开头的入口外均以 remote_image. 为前缀。

## A　第四阶段数据流与调用顺序

```mermaid
flowchart TD
 A["C3 选择来源，C1 校验配置"] --> B{"输入类型"}
 B -->|原始航片| C["R1 清点，R3 调用 ODM 重建"]
 B -->|已有正射| D["R1 登记裁切，R3 校验覆盖与定位"]
 C --> D
 D --> E["R2 抽样、人工判读、QA"]
 B -->|卫星雷达| F["R1 配准，R2 水体候选与验证"]
 B -->|卫星光学| G["C2 适用性及预测，R2 空间复核"]
 G -->|同事件可选| E
 F -->|只作背景| K["C1 生成运行清单，C3 分层展示"]
 G --> K
 E -->|无路网或未判读| K
 E -->|已确认且在有效期| H["R3 基线与更新后路线、重点区对照"]
 H --> K
 D -.->|仅已批准的跨源实验| I{"C2 整对输入适用"}
 I -->|未知或不适用| E
 I -->|通过| G
```

本附件与任务书 v1.1 一同执行。以提交 21b4f76 为核对基线。编号用于任务分派和测试回执。已接入表示存在调用实现，仍需本轮验收。待补齐表示源码有签名但函数体抛出 NotImplementedError。新增表示本轮指定接口。

原片路径　C3 选择模式 → C1 校验请求 → R1 清点航片 → R3 运行 ODM → R1 登记、裁切与有效区 → R3 质量检查 → R2 抽样模板 → 人工填报 → R2 导入、质检、关联 → R3 道路更新与决策 → C1 落盘 → C3 展示。已有正射跳过航片清点和重建，保留登记与质检。

卫星路径　R1 提供同一网格的双时相影像 → R2 独立核验水体候选或 C2 运行光学推理 → R2 复核结果位置 → C1 按事件登记 → C3 展示。SAR 和 RGB 分开处理。洪水只作背景，不能自动把相交道路置为 blocked。

训练路径　R1 数据清单和 R2 独立标注 → C2 分组、训练、验证选型、冻结测试、打包 → C1 校验版本与权重 → C3 展示。训练在 C2 机器离线进行，不由网页启动。

无卫星时不要构造虚假的 DamageResult。R2 使用灾前建筑底图与正射进行对象核查。原始模型输出只读。没有经验证的建筑分级输入时，重点区损毁项保持缺失。

| 交接点 | 写入人和交付物 | 接收人及拒绝条件 |
| --- | --- | --- |
| 影像 | R1 资产清单、研究区、有效区、正射及许可 | C1 核对来源、时间与位置。无定位只可预览，跨事件不叠加。 |
| 核查 | R2 模板及同名 manifest、QA、证据、道路更新 | R3 只应用本事件、未过期且人工确认的记录。无证据不更新。 |
| 决策 | R3 同时刻的 before、after 路线及评分 | C1 检查参数一致，C3 只比较共同可达对，单列新增不可达。 |
| 发布 | C1 写 summary.json，C3 读取清单 | 不把实时比较 JSON 直接改名。模型失败时保留人工路径。 |

函数签名中无默认值即调用时必须传入，类型含 None 表示允许显式传空。星号之后只能用关键字传参。对象内部字段见附录 C。时间统一带时区，长度为米，面积为平方米，概率和比例为 0 至 1。Path 在 JSON 中写成项目相对路径。

## B　分岗位函数清单

## R1　数据接入与配准

### R1-01　inventory_raw_photos（已接入）

模块 `modules.data.ortho`。递归清点输入，核对实际交给重建引擎的数量。

```python
inventory_raw_photos(image_directory: Path) -> dict[str, Any]
```

| 输入参数 | 含义与约束 |
| --- | --- |
| image_directory | 原片目录，保留 EXIF，提交给 ODM 前去重平铺 |

**输出与交接**　字典含 image_directory 原目录、image_count 数量、total_bytes 字节数、suffix_counts 后缀计数、gps_tagged_images 定位标签数、camera_models 相机型号、warnings 警告。结果给 R3，空目录不启动重建。

### R1-02　register_stage3_ortho（已接入）

模块 `modules.data.ortho`。登记来源、裁切正射、检查有效范围并写入资产台账。

```python
register_stage3_ortho(*, event_id: str, ortho_path: Path, study_area: StudyArea, target_crs: str, output_dir: Path, source: str, license_id: str, source_type: Literal['satellite', 'uav_orthomosaic', 'public_orthomosaic']='uav_orthomosaic', is_substitute: bool=False, asset_id: str | None=None, acquired_at: datetime | None=None, retrieved_at: datetime | None=None, source_url: str | None=None, resampling: ResamplingName='nearest', quality_notes: str | None=None, limitations: tuple[str, ...]=(), catalog_path: Path | None=None, raw_photo_dir: Path | None=None) -> Stage3OrthoBundle
```

| 输入参数 | 含义与约束 |
| --- | --- |
| event_id | 事件唯一编号 |
| ortho_path | 源正射 GeoTIFF 路径 |
| study_area | 研究区对象，边界指向有坐标的矢量文件 |
| target_crs | 输出米制坐标系 |
| output_dir | 本批次交付目录 |
| source | 可追溯的提供方或采集说明 |
| license_id | 许可编号，未知时限制发布 |
| source_type | 真实来源类型，不能靠文件后缀推断 |
| is_substitute | 是否替代资料，示例必须为 True |
| asset_id | 源资产编号，空时自动生成 |
| acquired_at | 实际采集时间，未知禁用自动推理 |
| retrieved_at | 获取时间，不代替采集时间 |
| source_url | 来源链接，线下资料可空 |
| resampling | 重采样算法，分类栅格取 nearest |
| quality_notes | 定位与影像质量说明 |
| limitations | 适用限制列表 |
| catalog_path | 指定台账，空时使用输出目录下 assets.json |
| raw_photo_dir | 原片清点目录，只有现成正射可空 |

**输出与交接**　Stage3OrthoBundle 给 C1、R2 和 R3。包括 ortho_asset.json、ortho.tif、有效区、ortho_clip_report.json 与 assets.json。无 CRS、无交集退回。

### R1-03　validate_clipped_ortho（已接入）

模块 `modules.data.ortho`。独立复读并检查裁切产物，防止输入被改写。

```python
validate_clipped_ortho(source: RasterAsset, clipped: RasterAsset, area: StudyArea, target_crs: str, *, source_sha256: str, coverage_tolerance_px: float=1.5) -> RasterValidationReport
```

| 输入参数 | 含义与约束 |
| --- | --- |
| source | 原始影像 |
| clipped | 裁切后资产 |
| area | 研究区 |
| target_crs | 目标坐标系 |
| source_sha256 | 处理前源文件 SHA-256 |
| coverage_tolerance_px | 边界容差，单位像素 |

**输出与交接**　RasterValidationReport 报告投影、像元、外框覆盖与校验异常。实际有效覆盖另按掩膜计算。

### R1-04　prepare_pair（待补齐）

模块 `modules.data.interfaces`。为两期影像建立共同网格与联合有效掩膜。

```python
prepare_pair(pre: RasterAsset, post: RasterAsset, area: StudyArea, target_crs: str, grid: GridSpec, resampling: ResamplingName, output_dir: Path) -> PreparedInputs
```

| 输入参数 | 含义与约束 |
| --- | --- |
| pre | 灾前影像 |
| post | 灾后同传感器影像 |
| area | 同一研究区 |
| target_crs | 目标投影 |
| grid | 统一宽高与仿射变换 |
| resampling | 连续影像插值方式，掩膜使用最近邻 |
| output_dir | 准备结果目录 |

**输出与交接**　PreparedInputs 交 R2。无重叠、投影未知或无共同有效像元时拒绝。

### R1-05　prepare_model_inputs（待补齐）

模块 `modules.data.interfaces`。校验 C2 输入规格并准备光学影像。

```python
prepare_model_inputs(pre: RasterAsset | None, post: RasterAsset, area: StudyArea, spec: ModelInputSpec, output_dir: Path) -> PreparedInputs
```

| 输入参数 | 含义与约束 |
| --- | --- |
| pre | 灾前资产，本版模型必需 |
| post | 灾后光学资产 |
| area | 研究区 |
| spec | 模型波段、分辨率和时相要求 |
| output_dir | 输出目录 |

**输出与交接**　PreparedInputs 交 C2。当前网页已有独立影像处理路径，不能把此占位入口视作已接通。

## R2　核验与对象关联

### R2-01　evaluate_flood_thresholds（已接入）

模块 `modules.flood.interfaces`。对比候选水体阈值，保存选择依据。

```python
evaluate_flood_thresholds(inputs: PreparedInputs, candidates: Sequence[FloodOptions], reference: Path | None, output_dir: Path) -> ThresholdReport
```

| 输入参数 | 含义与约束 |
| --- | --- |
| inputs | 已配准雷达对及联合有效掩膜 |
| candidates | 非空阈值方案列表 |
| reference | 独立参考范围，空时不报告精度 |
| output_dir | 评价结果目录 |

**输出与交接**　ThresholdReport 交 R3。记录候选、入选参数、有无参考及选择理由。禁止用最终测试区调参。

### R2-02　run_flood_baseline（已接入）

模块 `modules.flood.interfaces`。在固定参数下计算水体候选。

```python
run_flood_baseline(request: FloodRequest) -> FloodResult
```

| 输入参数 | 含义与约束 |
| --- | --- |
| request | 含事件、区域、准备好的输入、阈值和输出路径 |

**输出与交接**　FloodResult 含 flood_mask 与 flood_polygons，供 C1 登记。0 非候选、1 候选、255 未知。

### R2-03　check_damage_geography（已接入）

模块 `modules.flood.interfaces`。检查预测对象、建筑与切片的空间一致性。

```python
check_damage_geography(result: DamageResult, buildings: Path, tile_index: Path, expected_crs: str, match_tolerance_m: float, output_dir: Path) -> SpatialQAReport
```

| 输入参数 | 含义与约束 |
| --- | --- |
| result | 模型结果 |
| buildings | 参考建筑面文件 |
| tile_index | 切片索引 |
| expected_crs | 应使用的投影 |
| match_tolerance_m | 几何匹配容差，米 |
| output_dir | 疑点和质检目录 |

**输出与交接**　SpatialQAReport 交 C3。失败不得作为正式关联结果，警告项须允许定位复查。

### R2-04　create_review_layer（已接入）

模块 `modules.flood.interfaces`。只从有效影像覆盖范围抽样，生成空白核查模板。

```python
create_review_layer(ortho: RasterAsset, buildings: Path, roads: Path | None, spec: ReviewSpec, output_path: Path) -> ReviewTemplate
```

| 输入参数 | 含义与约束 |
| --- | --- |
| ortho | 登记后的正射 |
| buildings | 含 building_id 的建筑面 |
| roads | 含 edge_id 的道路，空时跳过道路 |
| spec | 事件、时间、抽样数及种子 |
| output_path | 模板 CSV 路径 |

**输出与交接**　ReviewTemplate 与同名 .manifest.json 交判读人。初始状态 pending，不自动填入预测。

### R2-05　ingest_review（已接入）

模块 `modules.flood.interfaces`。导入已判读模板并核查事件和人员一致性。

```python
ingest_review(review_file: Path, event_id: str, reviewer_id: str) -> ReviewResult
```

| 输入参数 | 含义与约束 |
| --- | --- |
| review_file | 保留 15 列的判读 CSV |
| event_id | 预期事件 |
| reviewer_id | 本次核查人的组内代号 |

**输出与交接**　ReviewResult 指向核查表，传 qa_review。混入其他事件、人员或非法状态时拒绝。

### R2-06　qa_review（已接入）

模块 `modules.flood.interfaces`。复核编号、坐标、证据、时间和重复记录。

```python
qa_review(review: ReviewResult, ortho: RasterAsset, buildings: Path, roads: Path | None, snap_tolerance_m: float) -> ReviewQAReport
```

| 输入参数 | 含义与约束 |
| --- | --- |
| review | 导入的核查结果 |
| ortho | 判读所用正射 |
| buildings | 抽样原建筑面 |
| roads | 抽样原道路或空 |
| snap_tolerance_m | 允许偏移距离，米，联调取 1 |

**输出与交接**　ReviewQAReport 与 review_qa.json。fail 停止，warning 记录未核查和无法判断。

### R2-07　join_uav_review（已接入）

模块 `modules.flood.interfaces`。复检后关联建筑与道路，筛选可生效的状态。

```python
join_uav_review(buildings: Path, roads: Path | None, review: ReviewResult, snap_tolerance_m: float, output_dir: Path) -> ReviewResult
```

| 输入参数 | 含义与约束 |
| --- | --- |
| buildings | 同批建筑 |
| roads | 同批道路或空 |
| review | 已导入且含模板来源的核查结果 |
| snap_tolerance_m | 与 QA 相同的容差，米 |
| output_dir | 关联产物目录 |

**输出与交接**　ReviewResult 的 review_result、review_qa、road_state_updates 分别指向关联图层、质检和道路更新。交 R3、C1。

## R3　正射重建与救援分析

### R3-01　build_orthomosaic（已接入）

模块 `modules.uav.interfaces`。从重叠航片调用外部 ODM 重建，或接收已有 ODM 正射导出。

```python
build_orthomosaic(request: OrthomosaicRequest) -> RasterAsset
```

| 输入参数 | 含义与约束 |
| --- | --- |
| request | 原片、定位、控制点、研究区和输出目录 |

**输出与交接**　RasterAsset 给 R1 登记。已有导出会优先复用，真实拼接验收使用空目录。引擎、输入或坐标缺失时报告失败。另交命令、日志、照片数和耗时。

### R3-02　check_orthomosaic（已接入）

模块 `modules.uav.interfaces`。检查栅格有效比例及独立检查点精度。

```python
check_orthomosaic(asset: RasterAsset, check_points: Path | None, target_crs: str, min_coverage: float) -> OrthomosaicQualityReport
```

| 输入参数 | 含义与约束 |
| --- | --- |
| asset | 标准正射 |
| check_points | 独立检查点 CSV 或空 |
| target_crs | 目标米制坐标 |
| min_coverage | 栅格有效像元下限，现有页面传 0.80 |

**输出与交接**　OrthomosaicQualityReport 交 C1。无检查点时 RMSE 留空。此函数的比例不是研究区内有效覆盖。

### R3-03　measure_aoi_coverage（新增）

模块 `modules.uav.stage4`。单算研究区内有效面积，防止外框覆盖掩盖空洞。

```python
measure_aoi_coverage(asset: RasterAsset, area: StudyArea, target_crs: str, minimum: float=0.9) -> QualityReport
```

| 输入参数 | 含义与约束 |
| --- | --- |
| asset | 含有效掩膜的标准正射 |
| area | 研究区边界 |
| target_crs | 面积计算使用的米制投影 |
| minimum | 最低有效覆盖比例 |

**输出与交接**　QualityReport 的 metrics 必含 aoi_m2、valid_m2、valid_ratio。有效区与研究区求交后除以研究区面积，低于阈值 warning，零有效面积 fail。

### R3-04　build_road_graph（已接入）

模块 `modules.decision.interfaces`。将已处理交叉口的道路生成端点图。

```python
build_road_graph(roads_path: Path, spec: NetworkSpec) -> RoadGraph
```

| 输入参数 | 含义与约束 |
| --- | --- |
| roads_path | 带唯一编号的道路矢量 |
| spec | 方向、速度、吸附与状态字段规则 |

**输出与交接**　RoadGraph 含 nodes_path、edges_path，交 R2 抽样与 R3 基线。分段保留 source_edge_id，不按线交点自动连通。

### R3-05　update_road_states（已接入）

模块 `modules.decision.interfaces`。按证据和时间更新基础道路状态，不覆盖基线。

```python
update_road_states(base_states: Path, review: ReviewResult, as_of: datetime, output_path: Path) -> RoadStateUpdateResult
```

| 输入参数 | 含义与约束 |
| --- | --- |
| base_states | 基础边文件 |
| review | R2 关联后的结果 |
| as_of | 决策时刻 |
| output_path | 新有效边文件路径 |

**输出与交接**　RoadStateUpdateResult 给路线模块。保留接受、拒绝和原因清单，过期或旧记录不得覆盖新状态。

### R3-06　plan_routes（已接入）

模块 `modules.decision.interfaces`。计算每组起终点的候选路径及不可达对。

```python
plan_routes(request: DecisionRequest) -> RouteResult
```

| 输入参数 | 含义与约束 |
| --- | --- |
| request | 事件、道路、救援点、路由策略及可选背景 |

**输出与交接**　RouteResult 交 C1、C3。路线含起终点、顺序、米制长度、成本与边编号。未知道路默认排除。

### R3-07　rank_priority_areas（已接入）

模块 `modules.decision.interfaces`。对 1 km 网格计算重点区得分。

```python
rank_priority_areas(request: DecisionRequest, routes: RouteResult) -> PriorityResult
```

| 输入参数 | 含义与约束 |
| --- | --- |
| request | 与路径计算一致的请求 |
| routes | 同事件同区同一批路线 |

**输出与交接**　PriorityResult 包含网格分数、缺失项及实际权重，交 C3。可用项重新归一化，无有效分量时分数为空。

### R3-08　compare_decisions（新增）

模块 `modules.decision.stage4`。固定输入比较道路核查前后的可达性。

```python
compare_decisions(before: DecisionResult, after: DecisionResult, before_options: RouteOptions, after_options: RouteOptions) -> DecisionComparison
```

| 输入参数 | 含义与约束 |
| --- | --- |
| before | 核查前决策 |
| after | 核查后决策 |
| before_options | 核查前路由参数 |
| after_options | 核查后路由参数 |

**输出与交接**　DecisionComparison。只汇总共同可达端点对，新增可达和不可达单列。除核查更新外输入或策略不一致时禁止归因。

## C1　任务编排与运行清单

### C1-01　load_stage4_config（新增）

模块 `workflows.stage4`。解析 UTF-8 配置，逐字段检查互斥、条件必填和项目内路径。

```python
load_stage4_config(path: Path, project_root: Path) -> Stage4Config
```

| 输入参数 | 含义与约束 |
| --- | --- |
| path | 任务 JSON 文件 |
| project_root | 用于解析相对路径的项目根目录 |

**输出与交接**　Stage4Config 见附录 D。缺字段或非法组合抛 ValueError 并列出字段名，不创建运行产物。

### C1-02　run_stage4（新增）

模块 `workflows.stage4`。按任务模式调用处理模块，允许无卫星、无模型运行核查。

```python
run_stage4(config: Stage4Config) -> PipelineRunResult
```

| 输入参数 | 含义与约束 |
| --- | --- |
| config | 已校验的任务配置，包含加载器解析出的项目根目录 |

**输出与交接**　PipelineRunResult。卫星分级记 stage2，无人机核查及跨源实验记 stage3。第四阶段是项目迭代期，不向 Stage 添加非法值。

### C1-03　assemble_decision（新增）

模块 `workflows.stage4`。整理同批路线、网格和道路的路径与元数据。

```python
assemble_decision(routes: RouteResult, priority: PriorityResult, road_network: Path, rescue_points: Path, output_dir: Path) -> DecisionResult
```

| 输入参数 | 含义与约束 |
| --- | --- |
| routes | 路线结果 |
| priority | 重点区结果 |
| road_network | 本次使用的路网边文件 |
| rescue_points | 救援点文件 |
| output_dir | 本批 before 或 after 子目录 |

**输出与交接**　DecisionResult 的 artifacts 至少含 routes、priority_areas、road_network、rescue_points。元数据记录参数及基础数据版本，供 R3 比较与 C3 展示。

### C1-04　write_run_summary（已接入）

模块 `workflows.stage3`。将运行结果写入机器可读清单。

```python
write_run_summary(result: PipelineRunResult, output_path: str | Path) -> Path
```

| 输入参数 | 含义与约束 |
| --- | --- |
| result | 已汇总的运行结果对象 |
| output_path | summary.json 目标路径 |

**输出与交接**　返回实际清单路径。C3 从清单读取产物；保留原 review_comparison.json，不能直接改名替代。

## C2　模型训练、评估与推理

### C2-01　build_dataset（待补齐）

模块 `modules.damage.interfaces`。按事件隔离并检查样本重复和空间泄漏。

```python
build_dataset(manifest: DatasetManifest) -> DatasetBundle
```

| 输入参数 | 含义与约束 |
| --- | --- |
| manifest | 含授权、样本、事件和分组的清单 |

**输出与交接**　DatasetBundle 交训练程序。输出划分列表和交叉检查报告，事件隔离另附清单，不随意修改现有 split_strategy 枚举。

### C2-02　train_model（待补齐）

模块 `modules.damage.interfaces`。按固定种子和配置离线训练。

```python
train_model(dataset: DatasetBundle, config: TrainingConfig) -> ModelArtifact
```

| 输入参数 | 含义与约束 |
| --- | --- |
| dataset | 已冻结的数据划分 |
| config | 训练超参数及设备 |

**输出与交接**　ModelArtifact 交评估与打包。保存权重、训练日志和数据版本。原始、加权、平衡采样分目录执行。

### C2-03　evaluate_model（待补齐）

模块 `modules.damage.interfaces`。在指定划分上计算定位和给定轮廓分级指标。

```python
evaluate_model(artifact: ModelArtifact, split: DatasetSplit) -> EvaluationReport
```

| 输入参数 | 含义与约束 |
| --- | --- |
| artifact | 冻结模型及训练记录 |
| split | 验证或独立测试样本 |

**输出与交接**　EvaluationReport 包含每类指标、混淆矩阵、样本量、排除规则。验证集选型，冻结后才评测试集。

### C2-04　evaluate_end_to_end（新增）

模块 `modules.damage.stage4`。评价自动定位到分级的完整链路。

```python
evaluate_end_to_end(artifact: ModelArtifact, split: DatasetSplit, output_dir: Path, iou_threshold: float=0.5) -> EvaluationReport
```

| 输入参数 | 含义与约束 |
| --- | --- |
| artifact | 冻结的模型产物 |
| split | 独立标注样本 |
| output_dir | 输出目录 |
| iou_threshold | 对象匹配交并比下限 |

**输出与交接**　EvaluationReport 加匹配表和漏检图。几何一对一匹配，错类同时计真实类 FN 和预测类 FP，未分类不删除。

### C2-05　package_model（待补齐）

模块 `modules.damage.interfaces`。生成可复现的版本清单。

```python
package_model(artifact: ModelArtifact, spec: ModelInputSpec, class_map: ClassMap, evaluation: EvaluationReport, output_dir: Path) -> ModelManifest
```

| 输入参数 | 含义与约束 |
| --- | --- |
| artifact | 已训练模型 |
| spec | 模型输入约束 |
| class_map | 编码与损毁类映射 |
| evaluation | 对应版本评估 |
| output_dir | 新版本目录 |

**输出与交接**　ModelManifest 交 C1，附 SHA-256、依赖及固定样例。权重另发，不覆盖旧模型。

### C2-06　predict（待补齐）

模块 `modules.damage.interfaces`。统一卫星预测入口，复用实际适配器。

```python
predict(request: DamageRequest, options: InferenceOptions) -> DamageResult
```

| 输入参数 | 含义与约束 |
| --- | --- |
| request | 含事件与模型标识、双时相资产和轮廓的请求 |
| options | 设备、阈值及分批参数 |

**输出与交接**　DamageResult 含 damage_vector、tile_index、metadata。基线实际调用 final_adapter.HierarchicalDamageAdapter.predict；无轮廓时先由 local_optical.locate 生成候选。

### C2-07　check_applicability（已接入）

模块 `modules.damage.interfaces`。检查来源、波段、分辨率与时相。

```python
check_applicability(manifest: ModelManifest, asset: RasterAsset) -> ApplicabilityReport
```

| 输入参数 | 含义与约束 |
| --- | --- |
| manifest | 已校验模型清单 |
| asset | 拟输入资产 |

**输出与交接**　ApplicabilityReport 交 C1 和 C3。unknown 或 not_applicable 禁止自动推理。通过单资产检查仍需校验影像对。

### C2-08　predict_uav（已接入）

模块 `modules.damage.interfaces`。只有跨传感器实验获准且整对输入通过适用性检查才调用模型。

```python
predict_uav(request: DamageRequest, options: InferenceOptions, *, manifest: ModelManifest | None=None, predictor: UavPredictor | None=None, project_root: str | Path | None=None) -> DamageResult
```

| 输入参数 | 含义与约束 |
| --- | --- |
| request | 带真实来源的请求 |
| options | 推理配置 |
| manifest | 指定清单，空时按注册模型查找 |
| predictor | 可注入的预测函数，空时用默认运行时 |
| project_root | 模型文件解析根目录 |

**输出与交接**　DamageResult 记录适用性。无法证明适用时抛 UavInferenceDisabled，C1 转人工。UavPredictor 接收 DamageRequest 和可空 InferenceOptions，返回 DamageResult。

## C3　交互入口与地图展示

### C3-01　show_stage4（新增）

模块 `app.stage4`。提供已有正射和原片两个选项，调用 C1 校验、运行并显示结果。

```python
show_stage4(project_root: Path, config_path: Path | None=None) -> PipelineRunResult | None
```

| 输入参数 | 含义与约束 |
| --- | --- |
| project_root | 项目根目录 |
| config_path | 本次配置路径，空时显示任务选择页 |

**输出与交接**　未提交返回 None；提交后返回本批 PipelineRunResult，切换事件清理旧图。不得直接执行用户提供的命令。

### C3-02　load_layers（已接入）

模块 `modules.visualization.interfaces`。按清单加载图层。

```python
load_layers(manifest: LayerManifest) -> Sequence[MapLayer]
```

| 输入参数 | 含义与约束 |
| --- | --- |
| manifest | 同一事件图层清单 |

**输出与交接**　MapLayer 序列供 render_map，缺文件须指出图层编号。

### C3-03　render_map（已接入）

模块 `modules.visualization.interfaces`。建立离线地图和视野。

```python
render_map(layers: Sequence[MapLayer], area: StudyArea, display_crs: str, max_raster_side_px: int, offline_basemap: Path | None=None) -> MapHandle
```

| 输入参数 | 含义与约束 |
| --- | --- |
| layers | 图层序列 |
| area | 研究区 |
| display_crs | 显示投影 |
| max_raster_side_px | 渲染栅格最长边像素数 |
| offline_basemap | 可选本地底图 |

**输出与交接**　MapHandle 仅在当前会话复用，后续图层挂在同一地图上。

### C3-04　render_damage_layer（已接入）

模块 `modules.visualization.interfaces`。按显示阈值绘制建筑预测。

```python
render_damage_layer(event_id: str, result: DamageResult, handle: MapHandle, confidence_display_threshold: float) -> LayerId
```

| 输入参数 | 含义与约束 |
| --- | --- |
| event_id | 当前事件 |
| result | 模型结果 |
| handle | 地图句柄 |
| confidence_display_threshold | 0 至 1 的显示置信度下限 |

**输出与交接**　返回图层编号。只筛选展示，不改写原始预测。

### C3-05　show_building_detail（已接入）

模块 `modules.visualization.interfaces`。按建筑编号查看等级和证据。

```python
show_building_detail(event_id: str, layer_id: str, building_id: str) -> FeatureDetail
```

| 输入参数 | 含义与约束 |
| --- | --- |
| event_id | 事件编号 |
| layer_id | 建筑图层编号 |
| building_id | 建筑唯一编号 |

**输出与交接**　FeatureDetail 含属性与几何，跨事件查询拒绝。

### C3-06　render_orthomosaic（已接入）

模块 `modules.visualization.interfaces`。绘制正射底图。

```python
render_orthomosaic(asset: RasterAsset, handle: MapHandle) -> LayerId
```

| 输入参数 | 含义与约束 |
| --- | --- |
| asset | 有定位的正射资产 |
| handle | 地图句柄 |

**输出与交接**　返回正射图层编号；标注来源、替代状态和未知范围。

### C3-07　render_review_layer（已接入）

模块 `modules.visualization.interfaces`。按判读状态区分显示对象。

```python
render_review_layer(result: ReviewResult, handle: MapHandle) -> LayerId
```

| 输入参数 | 含义与约束 |
| --- | --- |
| result | 核查关联结果 |
| handle | 地图句柄 |

**输出与交接**　返回核查图层编号。未核查、无法判断、过期不可显示为已确认。

### C3-08　render_routes（已接入）

模块 `modules.visualization.interfaces`。绘制候选路线。

```python
render_routes(result: DecisionResult | RouteResult, handle: MapHandle) -> LayerId
```

| 输入参数 | 含义与约束 |
| --- | --- |
| result | 决策或路线结果 |
| handle | 地图句柄 |

**输出与交接**　返回路线图层编号。无解时显示不可达，不能画直线替代。

### C3-09　render_priority_areas（已接入）

模块 `modules.visualization.interfaces`。按得分显示重点区。

```python
render_priority_areas(result: DecisionResult | PriorityResult, handle: MapHandle) -> LayerId
```

| 输入参数 | 含义与约束 |
| --- | --- |
| result | 决策或网格结果 |
| handle | 地图句柄 |

**输出与交接**　返回重点区图层编号。缺失分量与实际权重须可查询。

### C3-10　render_summary（已接入）

模块 `modules.visualization.interfaces`。刷新事件统计及缺项。

```python
render_summary(data: Sequence[ExposureReport] | DecisionResult, handle: MapHandle) -> None
```

| 输入参数 | 含义与约束 |
| --- | --- |
| data | 暴露报告序列或一套决策结果 |
| handle | 地图句柄 |

**输出与交接**　无返回值，更新当前地图摘要。核查前后各自保留。

### C3-11　query_feature（已接入）

模块 `modules.visualization.interfaces`。定位一个已加载要素。

```python
query_feature(event_id: str, layer_id: str, feature_id: str) -> FeatureDetail
```

| 输入参数 | 含义与约束 |
| --- | --- |
| event_id | 事件编号 |
| layer_id | 图层编号 |
| feature_id | 图层内对象编号 |

**输出与交接**　FeatureDetail 供侧栏展示。不可用其他事件中的同名编号兜底。

## C　输入输出对象字段字典

字段按基线源码顺序列出。无等号为必传，空元组和空字典按实例新建。继承 QualityReport 的报告同时包含其五个字段。路径型结果须同时交付对应文件。

`AssetStatus = Literal['planned', 'verified', 'acquired', 'usable']`

`Stage = Literal['stage1', 'stage2', 'stage3']`

`ResamplingName = Literal['nearest', 'bilinear', 'cubic', 'average', 'mode']`

`QualityStatus = Literal['pass', 'warning', 'fail']`

`DamageTask = Literal['building_damage', 'building_segmentation']`

`DamageClass = Literal['no-damage', 'minor-damage', 'major-damage', 'destroyed', 'un-classified']`

`Polarization = Literal['VV', 'VH']`

`CostMode = Literal['distance', 'time', 'risk_weighted']`

`RoadStatus = Literal['blocked', 'open', 'unknown']`

`Confirmation = Literal['confirmed', 'unconfirmed']`

`SplitName = Literal['train', 'val', 'test']`

ClassMap 为字符串编码到 DamageClass 的映射。LayerId 是图层编号字符串。JSONValue 为可序列化的值。SCHEMA_VERSION 为 2.0。

### StudyArea

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| identifier | str | 研究区编号 |
| boundary | str | 边界文件路径，正射登记必须为有坐标的矢量 |
| coordinate_reference_system | str = 'EPSG:4326' | 边界数据原始坐标系 |

### RasterAsset

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| asset_id | str | 资产编号 |
| path | Path | 本地栅格文件 |
| acquired_at | datetime &#124; None | 采集时刻，未知为空 |
| source | str | 来源描述 |
| coordinate_reference_system | str | 实际坐标系 |
| pixel_size_m | float &#124; None = None | 地面分辨率，米每像素 |
| bands | tuple[str, ...] = () | 文件中的波段顺序 |
| footprint | Path &#124; None = None | 影像足迹文件 |
| source_type | Literal['satellite', 'uav_orthomosaic', 'public_orthomosaic'] = 'satellite' | 真实传感器类别 |
| is_substitute | bool = False | 是否为替代数据 |
| quality_notes | str &#124; None = None | 质量和定位限制 |

### Stage3OrthoBundle

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| event_id | str | 灾害事件编号 |
| study_area_id | str | 研究区编号 |
| source_asset | RasterAsset | 原始正射 |
| ortho_asset | RasterAsset | 标准裁切正射 |
| catalog_path | Path | 台账文件 |
| report | RasterValidationReport | 裁切质检 |
| artifacts | dict[str, Path] | 产物键与路径 |
| warnings | tuple[str, ...] | 限制和警告 |

### GridSpec

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| transform | tuple[float, float, float, float, float, float] | 仿射系数 a,b,c,d,e,f |
| width | int | 列数 |
| height | int | 行数 |
| pixel_size_x_m | float | 横向分辨率，米 |
| pixel_size_y_m | float | 纵向分辨率，米 |

### PreparedInputs

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| pre_event | RasterAsset &#124; None | 灾前资产，单时相允许空 |
| post_event | RasterAsset | 灾后资产 |
| study_area_id | str | 研究区编号 |
| grid | GridSpec | 共同网格 |
| valid_mask | Path &#124; None | 有效像元掩膜 |

### ResultMeta

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| schema_version | Literal['2.0'] | 契约版本 |
| event_id | str | 事件编号 |
| study_area_id | str | 研究区编号 |
| input_asset_ids | tuple[str, ...] | 输入资产编号序列 |
| method | str | 方法名称 |
| method_version | str | 方法版本 |
| parameters | dict[str, JSONValue] = {} | 实际运行参数 |
| created_at | datetime = 当前 UTC 时间 | 生成时间 |
| warnings | tuple[str, ...] = () | 局限与提示 |

### CheckItem

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| name | str | 检查项 |
| status | QualityStatus | 检查结论 |
| expected | JSONValue | 预期值 |
| actual | JSONValue | 实测值 |
| message | str | 解释或失败原因 |

### QualityReport

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| status | QualityStatus | 总体检查等级 |
| checks | tuple[CheckItem, ...] = () | 检查明细 |
| metrics | dict[str, JSONValue] = {} | 指标名到实测值 |
| warnings | tuple[str, ...] = () | 警告列表 |
| artifacts | dict[str, Path] = {} | 证据文件索引 |

RasterValidationReport、ReviewQAReport、SpatialQAReport、NetworkReport 和 OrthomosaicQualityReport 完整沿用 QualityReport。正射指标包含 valid_pixel_fraction 有效像元比例、invalid_pixel_count 无效像元数量、horizontal_rmse_m 独立点平面误差（米）。

### FloodOptions

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| polarizations | tuple[Polarization, ...] | 所用雷达极化 |
| post_thresholds_db | dict[str, float] | 各极化灾后判水阈值 dB |
| pre_water_thresholds_db | dict[str, float] | 灾前水体阈值 dB |
| polarization_rule | Literal['single', 'all', 'any'] | 极化组合逻辑 |
| permanent_water_mask | Path &#124; None = None | 永久水体掩膜 |
| exclusion_mask | Path &#124; None = None | 排除区掩膜 |
| min_patch_area_m2 | float &#124; None = None | 最小斑块面积，平方米 |
| method | Literal['sar_post_threshold'] = 'sar_post_threshold' | 算法名称 |

### FloodRequest

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| event_id | str | 事件编号 |
| study_area | StudyArea | 研究区 |
| inputs | PreparedInputs | 同网格输入 |
| options | FloodOptions | 阈值配置 |
| output_dir | Path | 输出目录 |

### ThresholdReport　继承 QualityReport

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| candidate_options | tuple[FloodOptions, ...] | 所有待比较方案 |
| selected_options | FloodOptions | 选定方案 |
| reference_available | bool | 是否有参考真值 |
| selection_reason | str | 选择依据 |

### FloodResult

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| artifacts | dict[str, Path] | 水体掩膜及面图层路径 |
| meta | ResultMeta | 来源和算法元数据 |

### ExposureReport

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| meta | ResultMeta | 计算来源 |
| statistics_path | Path | 统计表 |
| affected_features_path | Path &#124; None | 受影响要素 |
| metrics | dict[str, float &#124; int &#124; None] | 指标数值，未知为空 |
| units | dict[str, str] | 各指标单位 |
| warnings | tuple[str, ...] = () | 缺项或误差提示 |

### OrthomosaicRequest

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| event_id | str | 事件编号 |
| study_area | StudyArea | 研究区 |
| image_directory | Path | 原片目录或 ODM 导出根目录 |
| positioning_source | Literal['GNSS', 'RTK', 'PPK', 'unknown'] | 定位方式 |
| control_source | Literal['GCP', 'none', 'unknown'] | 控制方式 |
| ground_control_points | Path &#124; None | 控制点文件，GCP 时必交 |
| output_dir | Path | 本次重建独立目录 |

### ReviewSpec

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| event_id | str | 事件编号 |
| review_as_of | datetime | 抽样核查时刻 |
| sample_n | int = 180 | 建筑目标数，上限 200 |
| road_sample_n | int = 30 | 道路目标数，上限 50 |
| seed | int = 42 | 抽样随机种子 |
| sampling_strategy | Literal['stratified_area'] = 'stratified_area' | 空间分层策略 |

### ReviewTemplate

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| event_id | str | 事件编号 |
| template_path | Path | CSV 路径 |
| sample_ids | tuple[str, ...] | 抽中建筑编号 |
| sample_n | int | 实抽建筑数 |
| seed | int | 随机种子 |
| eligible_count | int | 可抽建筑总数 |
| sampling_strategy | Literal['stratified_area'] | 抽样策略 |
| road_sample_ids | tuple[str, ...] = () | 抽中道路编号 |
| road_sample_n | int = 0 | 实抽道路数 |
| road_eligible_count | int = 0 | 可抽道路总数 |

### ReviewRecord

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| event_id | str | 事件编号 |
| object_type | Literal['building', 'road'] | 核查对象类型 |
| object_id | str | 建筑或路段唯一编号 |
| review_status | Literal['pending', 'reviewed', 'cannot_determine'] | 判读状态 |
| damage_class | DamageClass &#124; None | 建筑损毁等级 |
| road_status | RoadStatus &#124; None | 道路通行状态 |
| confirmation | Confirmation | 是否人工确认 |
| source | str | 来源资产编号 |
| evidence_uri | str &#124; None | 证据链接或文件 |
| reviewer_id | str | 核查人代号 |
| reviewed_at | datetime &#124; None | 判读时间 |
| expires_at | datetime &#124; None | 失效时间，未知为空 |
| notes | str | 依据与疑点 |

CSV 在 object_id 后另有 x、y 两列，为对象代表点在核查正射米制坐标系下的东向和北向坐标。保留程序生成的顺序与同名 manifest，不直接把复核页导出列当成导入模板。

### ReviewResult

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| artifacts | dict[str, Path] | 各步核查文件索引 |
| meta | ResultMeta | 事件、核查来源与参数 |

### NetworkSpec

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| crs | str | 路网米制坐标系 |
| edge_id_field | str | 道路编号列名 |
| direction_field | str &#124; None | 单行方向列名 |
| speed_field | str &#124; None | 速度列名 |
| snap_tolerance_m | float | 端点吸附容差，米 |
| default_speed_kmh | float | 默认速度，千米每小时 |
| one_way_values | tuple[str, ...] | 表示顺向单行的值 |
| blocked_field | str &#124; None | 道路通行状态列名 |

### RoadGraph

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| nodes_path | Path | 节点文件 |
| edges_path | Path | 路段文件 |
| crs | str | 米制投影 |
| directed | bool | 是否有向 |
| node_count | int | 节点数 |
| edge_count | int | 边数 |
| spec | NetworkSpec | 建网参数 |

### RoadStateUpdateResult

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| effective_states_path | Path | 更新后的边文件 |
| changes_path | Path | 逐条变更与拒绝原因 |
| accepted_count | int | 接受条数 |
| rejected_count | int | 拒绝条数 |
| as_of | datetime | 生效判断时刻 |
| report | QualityReport | 质量报告 |

### RouteOptions

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| start_ids | tuple[str, ...] | 起点编号 |
| goal_ids | tuple[str, ...] | 目标编号 |
| as_of | datetime | 道路状态判定时间 |
| cost_mode | CostMode = 'distance' | 最小化距离、时间或风险代价 |
| blocked_policy | Literal['exclude'] = 'exclude' | 确认阻断一律排除 |
| candidate_count | int = 1 | 每对端点候选数，至少 1 |
| unknown_policy | Literal['exclude', 'penalize'] = 'exclude' | 未知路段排除或惩罚 |
| unknown_penalty_factor | float = 10.0 | 未知代价倍数，至少 1 |
| max_detour_ratio | float &#124; None = None | 可接受的最大绕行比 |
| risk_multiplier | float = 1.0 | 风险倍数，大于 0 |

### PrioritySpec

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| crs | str | 网格米制投影 |
| population_reference | float | 人口归一化正参考值，人数 |
| grid_size_m | float = 1000.0 | 固定边长 1000 米 |
| origin_x_m | float = 0.0 | 网格原点横坐标，米 |
| origin_y_m | float = 0.0 | 网格原点纵坐标，米 |
| weights | dict[str, float] = 三项各 1/3 | damage、population、access 非负权重 |

### DecisionRequest

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| event_id | str | 事件编号 |
| study_area | StudyArea | 研究区 |
| road_network | Path | 路网边或更新后状态文件 |
| rescue_points | Path | 救援点文件 |
| route_options | RouteOptions | 路径规则 |
| priority_spec | PrioritySpec | 重点区配置 |
| flood_result | FloodResult &#124; None = None | 可选洪水背景 |
| damage_results | tuple[DamageResult, ...] = () | 同事件损毁结果集合 |
| review_result | ReviewResult &#124; None = None | 人工核查结果 |
| population_grid | Path &#124; None = None | 人口栅格，每像元人数 |
| blocked_roads | Path &#124; None = None | 额外禁止边清单 |

### RouteResult

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| meta | ResultMeta | 事件和参数 |
| routes_path | Path | 路线图层 |
| route_count | int | 实际路线条数 |
| unreachable_pairs | tuple[tuple[str, str], ...] | 不可达起终点对 |
| uncertain_count | int | 含未知边的路线数 |
| cost_mode | CostMode | 优化目标 |

### PriorityResult

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| meta | ResultMeta | 事件和参数 |
| priority_areas_path | Path | 重点区面图层 |
| weights_used | dict[str, dict[str, float]] | 每格实际使用权重 |
| score_component_keys | tuple[str, ...] | 分量名称 |
| area_count | int | 网格数 |

### DecisionResult

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| artifacts | dict[str, Path] | 决策文件索引 |
| meta | ResultMeta | 事件及输入版本 |

### DecisionSnapshot

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| run_id | str | 批次编号 |
| decision_result_path | Path | 决策描述文件 |
| confirmed_blocked_crossings | int | 穿越已确认阻断边次数 |
| reachable_goal_count | int | 可达目标数 |
| mean_distance_m | float &#124; None | 共同端点对平均距离，米 |
| mean_detour_ratio | float &#124; None | 平均绕行比 |
| unknown_edge_length_m | float | 未知边长度，米 |
| coverage | dict[str, float &#124; int &#124; None] | 有效覆盖统计 |

### DecisionComparison

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| event_id | str | 事件编号 |
| before | DecisionSnapshot | 核查前快照 |
| after | DecisionSnapshot | 核查后快照 |
| inputs_and_parameters_match | bool | 输入和规则是否可比 |
| comparable_pairs | tuple[tuple[str, str], ...] | 共同可达对 |
| newly_reachable_goal_ids | tuple[str, ...] | 新增可达目标 |
| newly_unreachable_goal_ids | tuple[str, ...] | 新增不可达目标 |
| warnings | tuple[str, ...] = () | 差异或限制 |

### DatasetItem

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| sample_id | str | 样本编号 |
| event_id | str | 事件编号 |
| scene_id | str | 场景编号 |
| image_pair_id | str | 图像对编号 |
| group_id | str | 防泄漏分组 |
| split | SplitName | 所属数据划分 |
| pre_event_path | Path &#124; None | 灾前图路径 |
| post_event_path | Path | 灾后图路径 |
| label_path | Path | 标签文件 |
| footprint_path | Path &#124; None | 轮廓文件 |
| source | str | 来源 |
| license_id | str | 许可编号 |

### DatasetManifest

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| dataset_name | str | 数据集名 |
| dataset_version | str | 数据版本 |
| items | tuple[DatasetItem, ...] | 样本列表 |
| source_url | str | 来源链接 |
| license_id | str | 许可编号 |
| split_strategy | Literal['scene_or_image_pair'] = 'scene_or_image_pair' | 契约内划分策略 |
| spatial_overlap_checked | bool = False | 是否检查空间重叠 |
| overlap_report_path | Path &#124; None = None | 重叠报告路径 |
| schema_version | Literal['2.0'] = SCHEMA_VERSION | 协议版本 |

### DatasetSplit

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| name | SplitName | 划分名称 |
| items | tuple[DatasetItem, ...] | 该划分内样本 |

### DatasetBundle

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| manifest | DatasetManifest | 完整清单 |
| splits | dict[str, DatasetSplit] | 按 train、val、test 取各划分 |

### TrainingConfig

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| seed | int | 随机种子 |
| epochs | int | 训练轮数 |
| batch_size | int | 批大小 |
| learning_rate | float | 初始学习率 |
| device | str | 设备 |
| train_split | str = 'train' | 训练划分名 |
| val_split | str = 'val' | 验证划分名 |
| test_split | str = 'test' | 测试划分名 |

### ModelArtifact

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| model_name | str | 模型名 |
| model_version | str | 不可变模型版本 |
| task | DamageTask | 任务类型 |
| weights_path | Path | 权重文件 |
| weights_sha256 | str | 权重校验值 |
| training_config | TrainingConfig | 训练配置 |
| dataset_manifest_path | Path | 数据清单 |
| trained_at | datetime | 训练结束时间 |

### EvaluationReport　继承 QualityReport

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| model_name | str | 模型名 |
| model_version | str | 模型版本 |
| dataset_name | str | 数据集 |
| dataset_version | str | 数据版本 |
| split | SplitName | 所评划分 |
| sample_count | int | 样本数 |
| class_counts | dict[str, int] | 各类数量 |
| seed | int | 随机种子 |
| split_strategy | Literal['scene_or_image_pair'] | 数据划分策略 |
| spatial_overlap_checked | bool | 空间检查标记 |
| per_class | dict[str, dict[str, float &#124; None]] | 各类分项指标 |
| confusion_matrix | tuple[tuple[int, ...], ...] | 混淆矩阵 |
| limitations | tuple[str, ...] = () | 已知局限 |

### ModelInputSpec

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| sensors | tuple[str, ...] | 允许的传感器 |
| bands | tuple[str, ...] | 要求的波段 |
| pixel_size_min_m | float | 最小米每像素 |
| pixel_size_max_m | float | 最大米每像素 |
| requires_pre_event | bool | 是否强制灾前图 |
| normalization | dict[str, float] | 缩放、均值及标准差 |
| tile_size_px | int | 切片边长，像素 |
| nodata_policy | str | 无效值处理规则 |

### InferenceOptions

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| tile_size_px | int &#124; None = None | 切片边长，像素 |
| overlap_ratio | float &#124; None = None | 相邻切片重叠率 |
| confidence_threshold | float &#124; None = None | 输出置信阈值 |
| device | str &#124; None = None | 设备名 |
| batch_size | int &#124; None = None | 单批切片或对象数 |

### InferenceLimits

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| tile_size_min_px | int = 1 | 最小切片边长 |
| tile_size_max_px | int &#124; None = None | 最大切片边长 |
| allowed_tile_sizes_px | tuple[int, ...] = () | 可选边长集合，像素 |
| overlap_ratio_max | float = 0.99 | 重叠率上限 |
| confidence_threshold_min | float = 0.0 | 最低置信阈值 |
| confidence_threshold_max | float = 1.0 | 最高置信阈值 |
| allowed_devices | tuple[str, ...] = ('cpu',) | 允许的设备 |
| batch_size_max | int &#124; None = None | 最大批量 |

### ObjectAggregationSpec

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| geometry_source | Literal['request_footprints', 'model_localization'] | 建筑几何来源 |
| id_rule | str | 编号生成规则 |
| background_code | int | 背景编码 |
| damage_class_map | ClassMap | 损毁编码表 |
| confidence_definition | Literal['mean_class_probability', 'majority_vote_fraction'] | 置信度定义 |
| low_confidence_policy | Literal['un-classified'] = 'un-classified' | 低置信输出策略 |
| tile_merge_rule | str = 'mean_probability_over_valid_overlap' | 切片拼接规则 |
| empty_pixel_policy | Literal['un-classified_null_confidence_with_reason'] = 'un-classified_null_confidence_with_reason' | 无有效像元策略 |

### ModelManifest

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| model_name | str | 模型名 |
| model_version | str | 模型版本 |
| task | DamageTask | 任务类型 |
| weights_path | Path | 权重路径 |
| weights_sha256 | str | 权重校验值 |
| input_spec | ModelInputSpec | 输入约束 |
| inference_defaults | InferenceOptions | 默认推理参数 |
| inference_limits | InferenceLimits | 覆盖参数边界 |
| object_aggregation | ObjectAggregationSpec | 对象聚合规则 |
| class_map | ClassMap | 类别编码 |
| dependencies | dict[str, str] | 依赖版本 |
| evaluation_path | Path | 评估报告路径 |
| schema_version | Literal['2.0'] = SCHEMA_VERSION | 契约版本 |

### DamageRequest

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| event_id | str | 事件编号 |
| study_area | StudyArea | 研究区 |
| post_event | RasterAsset | 灾后资产 |
| model_name | str | 模型名 |
| model_version | str | 模型版本 |
| pre_event | RasterAsset &#124; None = None | 灾前资产 |
| building_footprints | Path &#124; None = None | 建筑轮廓路径 |
| task | DamageTask = 'building_damage' | 任务类型 |

### DamageResult

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| artifacts | dict[str, Path] | 结果文件索引 |
| model_name | str | 模型名 |
| model_version | str | 版本 |
| meta | ResultMeta | 事件、输入和运行参数 |

### ApplicabilityReport　继承 QualityReport

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| applicability | Literal['applicable', 'not_applicable', 'unknown'] | 能否推理，独立于质量状态 |
| model_name | str | 模型名 |
| model_version | str | 模型版本 |
| asset_id | str | 被检查资产编号 |

### MapLayerSpec

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| layer_id | str | 图层编号 |
| event_id | str | 事件编号 |
| kind | Literal['raster', 'vector'] | 栅格或矢量 |
| path | Path | 文件路径 |
| crs | str | 图层坐标系 |
| asset_ids | tuple[str, ...] | 输入资产编号 |
| title | str | 显示名称 |
| style | dict[str, JSONValue] = {} | 样式 |
| min_zoom | int &#124; None = None | 最小缩放级 |
| max_zoom | int &#124; None = None | 最大缩放级 |

### LayerManifest

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| event_id | str | 事件编号 |
| layers | tuple[MapLayerSpec, ...] | 图层定义列表 |
| schema_version | Literal['2.0'] = SCHEMA_VERSION | 契约版本 |

### MapLayer

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| spec | MapLayerSpec | 图层定义 |

### MapHandle

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| map_id | str | 当前地图会话编号 |

### FeatureDetail

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| event_id | str | 事件编号 |
| layer_id | str | 图层编号 |
| feature_id | str | 要素编号 |
| properties | dict[str, JSONValue] | 属性键值 |
| geometry | dict[str, JSONValue] &#124; None = None | 可选几何 |

### PipelineRunResult

| 字段 | 类型及默认值 | 含义 |
| --- | --- | --- |
| run_id | str | 运行编号 |
| status | Literal['success', 'partial', 'failed'] | 成功、部分完成或失败 |
| event_id | str | 事件编号 |
| stage | Stage | 实际业务阶段 |
| artifacts | dict[str, Path] | 产物键到路径 |
| reports | dict[str, Path] | 报告键到路径 |
| started_at | datetime | 开始时间 |
| finished_at | datetime | 完成时间 |
| warnings | tuple[str, ...] = () | 降级和缺失信息 |

## D　新增 Stage4Config 配置

两个 JSON 是接口样例，不能直接传给 run_stage3。项目根目录由加载器注入，不写入配置。全部键必须出现，标 ? 的字段可填 null。

| 配置键 | 类型 | 含义与检查 |
| --- | --- | --- |
| config_version | str | 固定 stage4-proposal-1.1。 |
| mode | str | satellite_pair、uav_review 或 cross_sensor_eval。 |
| event_id | str | 事件编号，与所有输入一致。 |
| study_area_id | str | 研究区编号，对应 StudyArea.identifier。 |
| run_id | str | 批次唯一编号，不覆盖旧结果。 |
| area_path | Path | 带坐标的非空研究区面文件。 |
| target_crs | str | 当地米制投影，例如 EPSG:32650。 |
| assets_path | Path | 资产台账，按编号查真实来源。 |
| pre_event_id | str? | 灾前卫星资产，卫星与跨源模式必填。 |
| post_satellite_id | str? | 灾后卫星资产，卫星双图必填。 |
| damage_result_path | Path? | 已有同事件 DamageResult，核查可省。 |
| ortho_asset_path | Path? | 已登记 RasterAsset JSON，不直接填 TIFF。 |
| orthomosaic_request | OrthomosaicRequest? | 原片重建参数，内部事件及区域须与外层一致。 |
| buildings_path | Path? | 建筑面，逐栋核查必填。模型可先自动定位。 |
| roads_path | Path? | 道路矢量，核查道路和计算路线必填。 |
| rescue_points_path | Path? | 起点与目标点，计算路线必填。 |
| population_path | Path? | 每像元人数，缺失不视为零。 |
| review_path | Path? | 判读 CSV，空时只生成模板。 |
| as_of | datetime | 决策时刻，核查不得晚于此时间。 |
| model_manifest_path | Path? | 模型清单，调用模型时必填。 |
| allow_cross_sensor_inference | bool | 默认 false，仅在已批准的跨源实验中开启。 |
| unknown_policy | str | exclude 排除未知边或 penalize 增加代价。 |

无人机模式由已有正射和原片请求二选一。原片按 flight.csv 补齐采集来源和许可。跨源实验须有独立报告、模型清单、适用性及负责人批准。路径限定在项目内，ID 仅含字母、数字、短横线和下划线。

联调默认抽样种子 42、路网端点容差 1 米、默认速度 30 km/h、最短距离取 1 条、未知道路排除、人口参考 100 人、三项等权。仅为复现参数。reviewer_id 从判读表按单一人员分批读取，空时要求补填。

## E　文件交接与验收用例

| 交接文件 | 必需字段与约束 |
| --- | --- |
| 建筑、道路、点 | 建筑面含 building_id。道路线含 edge_id、status、confirmation。点含 point_id 及 point_type，取 rescue_base 或 target。建图后按 edges.gpkg 路段号判读。 |
| 检查点 CSV | reference_x、reference_y 为参考坐标，measured_x、measured_y 为测量值，统一用同一米制投影。 |
| 预测与核查 | damage_vector.gpkg 含 building_id、event_id、study_area_id、damage_class、confidence 和面几何。review_result.gpkg 存证据，road_state_updates.gpkg 只保留有效确认。 |
| 路线与网格 | 路线含 start_id、goal_id、rank、cost、length_m、edge_ids 和线几何。网格含 grid_id、score、missing_components、coverage_ratio、components 和面几何。 |
| 完整决策清单 | summary.json 的 artifacts 含 layer_manifest、orthomosaic_asset、review_result、decision_comparison。快照的 decision_result_path 指向决策文件。reports 含 orthophoto_quality、review_qa、network_report、road_state_update.report。 |
| 部分产物 | 只生成模板、缺路网等导致部分完成时记 partial，warnings 写明原因。失败记 failed。C3 仅展示已生成文件，不加载旧批次补缺。 |

| 用例 | 输入、操作及预期结果 |
| --- | --- |
| T01 R1/R3 | 原片目录无已有导出，真实执行 ODM。交日志、原片统计、正射与质检。复制 TIFF 只计接入。 |
| T02 C1/C3 | 无卫星、无权重，给正射与建筑底图。首轮生成模板，填报后以新 run_id 导入，显示逐栋证据。 |
| T03 R2/R3 | 确认、待核查、过期和缺凭证记录分别导入。仅合法确认可更新，其他拒绝或质检拦截。 |
| T04 R3/C1 | 固定端点，确认 BC:0 阻断，40 米变 50 米。再封唯一通道，必须返回不可达。 |
| T05 C2/C1 | 卫星清单检查无人机资产，返回 not_applicable，预测器调用次数为 0。 |
| T06 C2/R2 | 基线、加权、平衡采样按冻结划分复跑，分别交给定轮廓和端到端评估。 |
| T07 C3/C1 | 切换两个事件并导出，断网重启。图层、清单与导出事件一致，不串用旧证据。 |

回执逐函数填入测试编号、提交号、复跑命令、输入版本、实测、证据、结论与复核人。未达标项须写明原因和复测日期。
