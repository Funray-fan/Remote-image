# C3 第四阶段使用说明

分支为 feature/c3-stage4-ui。以 integration/stage3 的 46e0fb6 为基线，合入 C1 的 cd55ae8 和 R1 的 a9c1f3b。C3 按 v1.1 读取 C1 批次清单和登记产物。R2 人工核查、R3 路由使用当前已集成实现。

## 安装与启动

在第四阶段工作树根目录运行以下 PowerShell 命令。GIS 和网页依赖均使用仓库现有可选依赖。

~~~powershell
python -m pip install -e ".[ui,r2,r3]"
$env:PYTHONPATH = "src;."
python -m streamlit run app/main.py --server.address 127.0.0.1 --server.port 8514 --browser.gatherUsageStats false
~~~

浏览器打开 http://127.0.0.1:8514。端口占用时可改用尚未占用的本地端口。外网断开后，已有本机批次和导出的 HTML 地图仍可查看。

## 提交任务

- 首页的「卫星双时相」进入卫星任务。请求须含同事件的灾前、灾后卫星资产，并通过时相和像元网格检查。缺少模型结果时仍可用已登记建筑轮廓做独立判读。保存判读后，页面才显示该建筑的已有预测。CSV 可下载本批完整判读历史。
- 首页的「无人机灾后核查」可选「已有正射」和「原始航片任务」。已有正射使用登记后的 RasterAsset JSON，原片任务使用 C1 请求中的航片目录与 flight.csv。原片引擎由部署者配置，网页只传递校验后的请求。提交后可在历史批次继续查看清点、重建和质检步骤。
- 在「项目内任务 JSON 路径」填写相对工作树根目录的请求文件。参考 configs/c1-stage4-uav.example.json 和 configs/c1-stage4-raw.example.json 的字段结构。核查用建筑、道路须与正射采用同一米制投影。真实航片、权重、核查人信息和证据文件应留在项目的受控本地存储。

## 无人机人工核查

1. 首轮配置省略 review_path。已有正射、建筑轮廓满足条件时会登记待核查 CSV 与同名清单。图层可以显示正射和灾前轮廓。
2. 下载 CSV 和清单，放在同一目录并保持同名。按 R2 规范填写判读状态、核查人代号、证据索引和含时区的时间。填写新 run_id，并用 review_path 指向填报的 CSV，再次提交。页面通过对象编号查找已关联的人工证据。
3. 批次提供路网和救援点时，切换「核查前」与「核查后」。路线表显示米制长度、成本、候选路段及不可达端点。地图中的「重点区域」可查分项、缺失项和实际权重。只有 C1 登记的对照确认前后参数一致时，页面才显示共同可达端点的变化和新增不可达目标。

## 查看历史与离线导出

在「历史批次」先选事件，再选运行编号。页面读取本批 summary.json 和 run_manifest.json。切换事件会更新图层、对象查询和下载文件。部分完成批次可以展示已登记的产物，失败批次保留步骤和原因。

「下载本批运行清单」可用于交接。勾选要展示的图层后，使用「下载当前离线地图」。HTML 内含本次所选图层、事件、运行编号和快照，可直接在无网浏览器中打开。地图导出省略核查人信息与证据路径，逐栋核查表和受控证据按原交接权限保存。

## 合成复跑

~~~powershell
$env:PYTHONPATH = "src;."
python scripts/prepare_c3_stage4_demo.py --directory work/c3_stage4_demo
python -m pytest tests/unit/c3/test_stage4.py tests/integration/test_c1_stage4.py -q
~~~

脚本创建两个独立的合成事件。无人机事件 c3_stage4_demo_uav 含 template、reviewed、unreachable 三个批次。卫星事件 c3_stage4_demo_sat 含 preview 批次。输入和运行输出符合本机中文路径。重跑时为 --directory 选择新的末级目录名。

- template 生成两份待核查文件。reviewed 匹配一栋有人工证据的建筑，并应用 BC:0 的阻断。BASE 至 TARGET 的路线由 28 米变成 48 米。
- unreachable 再阻断 EC:0，核查后返回 BASE 至 TARGET 不可达。
- preview 展示合成卫星双图，可按 B-02 查看同一像元窗口。该批缺少模型，进入人工复核流程。

需要复验无 ODM 的失败路径时，确认本机环境未配置引擎，再在网页的「原始航片任务」提交 work/c3_stage4_demo/raw.json。该输入只包含合成清单。C1 在清单检查通过后，记录重建引擎缺失。

## 验收边界

当前合成结果验证了网页、核查交接、R3 Stage 3 路线与地图展示。真实航片 ODM 重建、独立检查点定位精度、联网外的新机器安装和实地效果需在团队联调环境复验。R3 的 Stage 4 覆盖计算及决策比较尚未出现在已合入的分支，C3 分别展示现有快照和已登记的质量指标。C2 的 Stage 4 模型与真实输入由对应岗位另行验收。

可编辑演示文稿、3 分钟演示、1 分钟备用录屏、四阶段截图及本机离线导出证据位于本地 outputs/c3-delivery/。组内复核以第四阶段 v1.1 的模板为准。
