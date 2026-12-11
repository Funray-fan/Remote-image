# R3 第三阶段交付

本交付在现有第一、二阶段整合基线上实现 R3 的六个公共接口，调用方式位于 `modules/uav/interfaces.py` 和 `modules/decision/interfaces.py`。机器契约沿用 v2。

## 安装和复跑

```powershell
python -m pip install -e ".[dev,r3]"
python -X utf8 -m pytest tests/unit/r3/test_stage3.py -q
python scripts/generate_contract_schemas.py --check
```

测试使用临时生成的米制道路、救援点、人工核查记录和正射小样例，验证直达路径、确认阻断后的绕行、过期记录拒绝、未知道路排除与惩罚、缺人口标记和正射有效像元比例。

本机全仓回归 203 项通过，schema 的 70 份 × 2 副本同步检查通过。新增接口结果在样例中通过公共对象契约校验。真实摄影测量重建与真实灾区救援效果尚待项目数据到位后验收。

## 正射接口

`build_orthomosaic(request)` 接收已有 ODM 工程目录，读取 `image_directory/odm_orthophoto/odm_orthophoto.tif` 并复制到独立输出文件。原始航片可使用本地安装的 OpenDroneMap CLI。环境变量 `REMOTE_IMAGE_ODM_COMMAND` 为 JSON 数组形式的命令前缀，例如 `["python", "/opt/ODM/run.py"]`。模块复制航片到新的 ODM 项目，调用 `--project-path`，可复制 ODM 格式的 GCP 文件为 `gcp_list.txt`。运行需要成熟摄影测量工具及有重叠的航片。本机的交付测试覆盖已有 ODM 成果接入路径，实际航片重建需要在摄影测量环境中另行验证。

`check_orthomosaic` 检查 CRS 和有效像元占比，计算缺失像元数。独立检查点 CSV 使用目标米制 CRS 中的 `reference_x,reference_y,measured_x,measured_y`，返回平面 RMSE。检查点身份、独立性由数据负责人确认。没有检查点时记录精度未知。成果有效像元占比只描述正射外包框内覆盖，研究区覆盖、拼接缝和影像时相仍需人工复核。

## 路网、状态和路线

- `build_road_graph` 先执行既有路网 QA。输入要求米制投影、唯一道路 ID、有效线。输出独立目录的 `nodes.gpkg`、`edges.gpkg` 和 `network_report.json`，返回公共 `RoadGraph`。节点按输入道路 ID 排序后进行端点捕捉。几何交叉点、立交层级须由上游拓扑处理明确，模块只连接端点。单向取自 `one_way_values`，方向沿输入线坐标顺序，反向单行应在输入中反转线坐标。状态字段使用 `open/blocked/unknown`，另带 `confirmation`，缺少确认时按未知处理。速度缺失按 NetworkSpec 默认值。
- `update_road_states` 接收 R2 `ReviewResult.artifacts["road_state_updates"]`。支持建图边 ID 或原道路 ID，原 ID 会更新对应所有分段。核查要求同事件、有效 ID、confirmed、有效时间区间、人员与证据。过期、未来、缺证据、旧记录或同批重复对象均拒绝。写出有效状态 GeoPackage 与逐记录 CSV。基础边文件的其他属性供后续路线继续使用。
- `plan_routes` 的 `road_network` 指向上述边文件或更新后的有效边文件，`rescue_points` 含唯一 `point_id`、`point_type` 和 Point 几何。按选定 start/goal 对运行最短路径及候选路径。确认阻断边排除，未知可排除或按系数加权。时间成本以秒、距离成本以米记录。risk_weighted 基于未知道路风险系数，洪水或建筑灾损尚不自动转换为道路风险。`blocked_roads` 可显式提供要排除的 edge_id 列表。
- 救援点吸附到最近节点，距离超过 50 m 拒绝运行，需上游提供接入点。记录边 ID、未知边数、阻断边数、成本、长度和不可达点对。相同节点的点对成本为零。before/after 调用方应保持相同起终点、时刻和成本参数，以更新后的边文件复跑。

## 重点区

`rank_priority_areas` 使用 PrioritySpec 的米制 CRS、原点和固定 1000 m 网格，与研究区相交后输出 GeoPackage。损毁分量为网格建筑代表点所属的四级损伤均值，未知类别排除并保留缺项。人口栅格约定每像元人口数，按有效值求和后以 population_reference 截断归一化。可达性分量为目标点中不可达的比例。缺失分量按可用权重重新归一，输出分项、缺项、研究区面积覆盖率和每格权重。边界上的对象暂按 within 处理，应在真实案例验收时复核边界计数。

## 下游交接

C1 调用公共接口，保存 before/after 参数与结果清单，负责整体比较。R2 提供人工判读和 QA 通过的核查记录。C3 加载路线与重点区标准 GeoPackage。真实无人机正射、独立检查点和道路判读到位后，需追加真实案例验收。当前工程测试覆盖 R3 算法交接，整站阶段三入口由 C1/C3 后续接入。
