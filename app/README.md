# UI 目录

C3 在此维护 Streamlit 应用入口和页面。UI 只调用 `workflows` 和标准结果对象，不在页面代码中实现遥感算法或重新计算统计指标。
# C3 地图页面

从仓库根目录安装 UI/GIS 依赖后启动：

```powershell
python -m pip install -e ".[ui,gis]"
streamlit run app/main.py
```

页面默认加载 `tests/fixtures/stage1_synthetic/layer_manifest.json`，可在侧栏替换为 C1/R2 交付的本地 manifest。

侧栏选择「阶段二 · 建筑灾损」可查看光学 RGB、逐建筑损毁等级、原始置信度、来源和模型版本。支持合成演示及已通过空间质检的本地推理结果；交接格式和复跑命令见 [阶段二说明](../docs/c3/stage2.md)。

侧栏选择「阶段三 · 核查与救援」会运行 C1 合成样例。可切换前后快照，也可加载本地阶段三运行清单。操作和文件约定见 [阶段三地图说明](../docs/c3/stage3.md)。

## 第四阶段

首页的卫星双时相和无人机灾后核查入口使用 C1 第四阶段任务配置。操作与合成复跑见 [C3 第四阶段使用说明](../docs/c3/stage4.md)。
