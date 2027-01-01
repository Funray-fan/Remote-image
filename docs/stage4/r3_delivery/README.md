# 第四阶段 R3 交付与验收记录

依据 [v1.1 分工](../../STAGE4_TEAM_ACCEPTANCE.md) 和 [接口表](../interfaces.md)。从 integration/stage3 的 46e0fb6 开发，代码 27931d9。结论为**可联调，真实航片重建待验**。本记录为 R3 自测，未代签下游复核。

## 作品报告初稿 · 救援分析与适用边界

系统从卫星洪水范围筛选关注区域，利用灾前后光学影像评估建筑，再将局部无人机正射、建筑底图和人工核查证据关联。缺少灾后卫星图时，合格正射可供人工判读。传感器适用性和独立评估通过前，保持跨源自动推理关闭。模型提升需 C2 在冻结测试集上报告四类宏平均 F1、端到端指标和错例，R2 提供独立真值。

R1 交平铺原片、航次和控制信息 → R3 运行 ODM，交 GeoTIFF、原片清单、命令和日志 → R1 登记与重投影 → R3 检查外框、像元、有效面积和定位误差 → R2 交带时间和凭证的对象核查 → R3 生成有效道路副本、变更表、候选路线与重点网格 → C1 保存两次决策和对照 → C3 展示地图和不确定性。没有建筑损毁或人口输入时保留缺项。

### 创新与局限

可检验的贡献是把影像可用范围、现场证据与路线变化串在一起。即使模型不适用，核查人员也能追溯哪条路因何时的证据被排除，哪些目标丧失可达性。采用同一组端点和策略重算，使绕行成本和新增不可达目标可以分开解释。当前实验仅支持流程可追溯和规则正确性，无法证明模型精度提升、实际节约时间或真实道路安全。

## 证据索引

|用例与性质|结果|复核位置|
|---|---|---|
|T01 接口模拟|桩进程接收 3 个占位文件并返回测试 TIFF，另测非零退出。未运行真实摄影测量|tests/unit/r3/test_stage4.py，build.json 与 odm.log|
|合成导出接入|外框 100%，栅格有效 28,800 / 33,740 即 85.36%，研究区有效 288 / 336 m² 即 85.71%，低于 90%。无独立点，RMSE 空|quality.json 中 registration、raster、effective|
|T03 模拟|确认且有效 1 条，待核查、过期、缺证据各拒绝 1 条。基线未改|tests/unit/r3/test_stage4.py，*.changes.csv|
|T04 模拟|BC:0 阻断，40 → 50 m，绕行比 1.25。封死通道后无共同可达对，距离留空。故意使用旧路线时检出 2 次穿越|test_t04_and_grid_boundary，另见 test_stage3.py 的单行逆行、未知排除和惩罚|
|真实 OSM 几何，模拟通行和封路|直连 326.24 m，绕行 3320.44 m，比值 10.178。再封出口后目标不可达。实际推荐候选穿越确认阻断 0 次|[逐案表](R3-路线对照.csv)，comparison.json，前后 decision_result.json|
|C1、C3 合成演示|demo_uav / reviewed 由 28 → 48 m，固定输入匹配，穿越 0。与 T04 几何不同|临时副本 outputs/demo_uav/stage4/reviewed/decision_comparison.json|

**网格手算**　T04 目标 (30,0) 恰在边界，按网格索引升序只归入 0:-1。损毁、人口缺失，可达性权重由 1/3 归一为 1。可达时得分 1 − 1/1 = 0，完全阻断时 1 − 0/1 = 1。无任何可用分量的网格保留空值。1 km 网格分数仅用于排查次序。

**统计口径**　路段端点连接，交叉和立交需上游处理，救援点距节点超过 50 m 拒绝。每对端点取首选线路，汇总共同可达对，绕行比用各对距离除以该对核查前非零距离再平均。未知长度按首选路径累计，阻断穿越检查全部候选。比较拓扑、端点、网格、配置和输入摘要，策略变化时禁止归因。旧版缺少 fixed_inputs 的网格应在同一版本重新生成。

## 复跑与交接

在仓库根目录，使用已安装 GIS 依赖的 Python。每次运行换新输出目录。原始数据、日志、模型和运行输出仅本地保留。

~~~powershell
$env:PYTHONPATH="$PWD/src;$PWD"
python -m pytest tests/unit/r3 -q
python scripts/generate_contract_schemas.py --check
python scripts/r3_stage4_road_case.py --roads data/zhuozhou/raw_roads.geojson --out work/r3_case
New-Item -ItemType Directory -Force work/r3_sample/odm_orthophoto
Copy-Item tests/fixtures/stage3_synthetic/ortho_source.tif work/r3_sample/odm_orthophoto/odm_orthophoto.tif
python scripts/r3_stage4_ortho.py --images work/r3_sample --area tests/fixtures/stage3_synthetic/ortho_area.geojson --out work/r3_quality --event fixture --source synthetic --license synthetic-fixture --positioning unknown --crs EPSG:32650 --acquired 2023-08-05T00:00:00+00:00 --reuse --substitute
~~~

道路源为本地涿州 OpenStreetMap 数据 © OpenStreetMap contributors，SHA-256 为 5C2EFE09E6356F7D628B9160729B00488D4DE6CD7E637286E46600F0FF011B3C。仅取 879606558、879606556、879606560、879606559 四段，假设双向开放，按 EPSG:32650 计算。选取最短边两端作救援点，未考虑子图外道路。缺少本地数据时可直接跑 T04。合入 C1 后道路命令追加 --c1 可用其打包器复核。

**真实重建复测**　先由 R1 提供同一航次平铺原片和授权，按实际安装配置 REMOTE_IMAGE_ODM_COMMAND 为本机 ODM 可执行命令的 JSON 字符串数组，REMOTE_IMAGE_ODM_VERSION 填实际引擎版本。命令需支持 --project-path 和本机项目路径。使用上面的正射脚本替换影像目录、时间、事件、来源、许可、定位方式、研究区和 CRS，去掉 --reuse 与 --substitute。可加 --gcp 指定控制点，--checkpoints 指定不同的独立点 CSV。审查 build/odm_*/build.json、odm.log、匹配与相机解算、三维重建、纠正及镶嵌各阶段记录，核对实际参与照片数。逐块标记接边、重影、空洞及禁用区。至少 5 个分散独立点且水平 RMSE ≤ 1 m 后再人工签认定位精度。当前缺少引擎、实拍航次和独立点，暂限人工复核。计划 2027-01-15 首轮复测，02-10 异机复现。

**集成记录**　R3 分支全套 255 项通过，补测 T03 后 R3 专项 12 项通过，双份 70 个契约同步。用 004f3df 临时副本覆盖 R3 模块，含 R1 a9c1f3b、C1 cd55ae8。C3 的 test_history_event_switch_and_fresh_session 默认 3 秒两次超时，临时副本仅把 AppTest 的 default_timeout 改为 30 秒，R1 单测、C1 阶段四集成、C3 阶段四单测共 46 项通过。C3 原分支未改。C2 4307669 单独维护训练工作，未参加本轮路线联调。R2 第四阶段独立交付待查。

**总验收安排**　C1 复算 T04，C3 核图层、单位及冷启动，R1 复核正射登记，R2 核凭证及真值，C2 提交独立测试对照。由 R3 收齐签字和复现记录后冻结候选版本。首轮演练演示无卫星核查和道路阻断，第二轮演练模型不适用、断网重启及误差答辩。演练与最终签认尚未进行。

[逐函数回执](函数交接与验收.csv) · [岗位回执](全员-验收回执.csv)
