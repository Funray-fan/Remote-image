# 三阶段本地运行与验收

双击项目根目录的 **启动网页.cmd**，打开 [本机网页](http://127.0.0.1:8501)。网页只监听本机。上传文件保存在 outputs/uploads，计算结果保存在 outputs/local，均排除在 Git 之外。页面刷新后会话中的选择可能丢失，请及时下载结果。

## 建议演示顺序

1. 阶段一选择涿州洪水，切换灾前、灾后与新增水体图层。可点击“运行涿州阶段一分析”重新计算。需要本机 data/zhuozhou 输入和配置中的背景数据。
2. 阶段二选择“本地影像测试”，勾选“使用内置双时相样例和建筑轮廓”，点击“运行建筑灾损识别”。本机 CPU 将校验权重并加载 C2 V2 适配器。模型版本仍为 v1。样例中两个对象均应为未损毁，置信度约为 0.760751 和 0.778026。
3. 保持同一网页会话，进入阶段三，选择“道路核查与重算”，点击“登记影像并生成核查模板”。选择 BC:0 和阻断，确认重算。样例路线从 AB、BC 的 40 米变为 AD、DC 的 50 米。青色显示路线，红色表示当前核查路段。每次从原路网独立计算，未累计上一次的编辑。
4. “合成演示”用于检查 C1 编排和 C3 图层展示，已有 C1 结果可通过“本地运行结果”打开。实时核查另存 review_comparison.json，不能当作 C1 的 summary.json 导入。

## 自己的输入

- 单图只预览。双时相分级需要同区域、配准且像素网格一致的两张光学卫星 RGB 图，8 位，每边 32 至 4096 像素。建议 1024 × 1024。系统检查尺寸及可用的坐标信息，不能自动证明现场位置、时相和配准正确。
- PNG、JPG、JPEG 需按数据来源填写 0.1–1 米/像素。计算使用无地理定位的局部坐标，仅作影像测试。自动定位按 512 像素滑窗运行，重叠区域平均概率，阈值 0.5，保留至少 9 像素的连通区域。相接的建筑可能被合并，漏检不能解释为未受损。
- GeoTIFF 要求北向上、带 CRS、三波段 RGB、有效覆盖及相同分辨率范围。可提供同区域建筑面 GeoJSON，建议提供唯一 building_id，没有编号时按顺序生成。轮廓需完整位于影像内。本地测试最多 1000 个对象。自行上传的文件需确认来源和许可。
- 关联洪水为可选项。先确认同一事件，再选择已完成的阶段一案例。系统在建筑代表点取样水体掩膜，输出候选、非候选或未知。不同事件、无有效交集时不能关联。该列只作参考，不参与模型分级或道路封闭。
- 阶段三可以接续 GeoTIFF 推理结果。道路 GeoJSON 需要 edge_id、status（open、blocked、unknown）和 confirmation（confirmed、unconfirmed），可选 observed_at、expires_at 带时区时间和 one_way=1。交叉口应预先断开并处理立交。救援点 GeoJSON 需要唯一 point_id 和 point_type（rescue_base、target）。点应在影像范围内，距网络端点不超过 50 米，起终点组合最多 100 对。
- 可选相同事件的灾后无人机正射 RGB GeoTIFF，否则以灾后卫星影像作替代，须人工检查位置和证据。网页检查适用性，不在无人机域自动推理。需要判读人确认，道路模板中未核查的条目不会自动成为通行结论。路网按端点连接，未知路段排除。重点区网格为 1 km，未提供人口时记录缺失并按可用分项重新归一化。

## 验收范围

涿州历史雷达复算得到水体候选面积 9,683,100 平方米，交叠建筑来源对象 8 个。固定光学样例采用合成影像和给定轮廓，真实模型预测与 C2 参考记录一致。浏览器另行测试了 PNG、JPG 自动定位和 GeoTIFF 加建筑面上传。R1 跨坐标系裁切、R2 核查导入、R3 道路更新、前后路线和重点区计算使用同一光学样例联测。

涿州与光学样例是不同案例。未完成同一真实灾区的雷达、光学、无人机和人工记录全链验证，也未验证真实航片重建、独立定位精度及救援效果。结果只供工程验收与人工复核。

## 复跑

新环境安装项目可选依赖 r2、r3、ui、optical、dev。按 [权重说明](c2/weight_sharing.md) 放置模型至 models/damage-two-stage-hierarchical-r50/v1/model.pt。Windows 本机从仓库根目录运行以下命令。

```powershell
$env:MKL_THREADING_LAYER="SEQUENTIAL"
$env:OMP_NUM_THREADS="1"
$env:PYTHONUTF8="1"
$env:PYTHONPATH="$PWD\src;$PWD"
.\.venv\Scripts\python.exe -m pytest tests -q
.\.venv\Scripts\python.exe scripts/generate_contract_schemas.py --check
powershell -ExecutionPolicy Bypass -File scripts/start-local.ps1 -Restart
```

没有本地 Release 权重时，真实模型回归测试会跳过。验收时需核实 tests/integration/test_local_three_stages.py 中 test_live_c2_to_review 确实执行。
