# 遥感灾损评估与救援决策辅助系统

**第四阶段独立整合版 · `integration/stage4` · 联调预验收**
程序基线 `adbcecc`。保留前三阶段和旧模型，新增公开实拍正射验收、人工核查与路线对照。该版本未合入 main。真实灾损精度和跨源模型仍待验收。

**[R2、C2 必读 · 待交成果、接入字段、测试与 PR 要求](docs/stage4/INTEGRATION_HANDOFF.md)**

|负责人|下一次交付|接入位置|
|---|---|---|
|R2|18 个对象诊断、独立完整标注区、人工核查及道路证据、水体复核|feature/r2-stage4-review → 本分支|
|C2|冻结划分下的训练对照、分级和端到端评估、版本化权重及复现样例|feature/c2-stage4-eval → 本分支|

[第四阶段本机验收](docs/stage4/LOCAL_ACCEPTANCE.md) · [实拍正射 T01](docs/stage4/r3_delivery/T01.md) · [数据及校验清单](data/manifests/r3_stage4_helenenschacht.json)

[在线任务书](docs/STAGE4_TEAM_ACCEPTANCE.md) · [逐函数参数及数据流](docs/stage4/interfaces.md) · [交付模板](docs/stage4/templates/) · [PDF 合订版](docs/contract/stage4-team-v1.1.pdf) · [Word 可编辑版](docs/contract/stage4-team-v1.1.docx)

## 获取并启动

请从本分支下载，直接下载 main 不包含这套整合内容。Windows 在新目录使用已安装的 Python 3.11 或可用的 Anaconda 环境运行下列命令。首次安装依赖需要网络。

```powershell
git clone --branch integration/stage4 --single-branch https://github.com/Funray-fan/Remote-image.git Remote-image-stage4
cd Remote-image-stage4
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/setup-local.ps1
$env:PYTHONPATH = "src;."
.venv/Scripts/python.exe scripts/prepare_c3_stage4_demo.py --directory work/c3_stage4_demo
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/start-stage4.ps1
```

访问 [本机第四阶段网页](http://127.0.0.1:8514/?stage=4)。GitHub 仅提供代码与文档。合成案例首次生成一次即可，后续只运行最后一行。进入「查看历史批次」，选 c3_stage4_demo_uav 下的 reviewed 看 28 米绕行至 48 米，选 unreachable 看目标不可达。另有 c3_stage4_demo_sat 的 preview 批次。

**实拍验收页需要本地数据。** 受控交接 T01 标准正射和配套文件后，按[本地准备说明](docs/stage4/LOCAL_ACCEPTANCE.md)生成批次，网页才显示「验收展示」。不带原件也可运行 `.venv/Scripts/python.exe scripts/r3_stage4_verify.py` 从清单复算 5 点水平 RMSE 0.147 米。裁切区有效覆盖 99.97%，原始整幅有效像元 70.11%，不通过整幅门槛，高程未签认。

**测试范围**　验收机带既有模型权重时 311 项通过。同机使用 Git 导出的干净副本复跑，310 项通过，1 项真实权重联测因缺少外置权重跳过。合成案例与实拍数据分开验收。

## 前三阶段演示路径

| 阶段 | 网页操作 | 所需材料 |
|---|---|---|
| 一　洪水影响 | 选择合成功能样例，查看水体候选、建筑及道路交叠 | 涿州复算还需按 [R2 说明](docs/r2/RUNBOOK.md) 准备本地数据 |
| 二　建筑灾损 | 无权重可查看合成演示。真实模型测试选择本地影像测试，使用内置双时相样例或上传已对齐的两期 RGB 图像 | 真实推理需单独下载 C2 权重。PNG、JPG 只做局部影像分析，地理关联需带坐标的 GeoTIFF |
| 三　核查与救援 | 可直接看合成演示。要实际重算，先运行阶段二内置模型样例，同一会话选择道路核查与重算，登记影像并确认 BC:0 阻断 | 模拟路线应从 40 米变为 50 米。自有数据需提供道路、救援点及适用的地理影像 |

阶段二的“逐栋复核”可读取本机已保存且配对完整的历史输入，逐栋对照、保存判读和导出。新下载的仓库不含个人历史批次。真实核查材料及大文件另行受控交接。

## 前三阶段 C2 旧模型和历史验收记录

从 [GitHub Release 下载 model.pt](https://github.com/Funray-fan/Remote-image/releases/download/c2-model-v1-20261208/model.pt)，放到 `models/damage-two-stage-hierarchical-r50/v1/model.pt`。网页可检查权重。模型版本为 v1，使用 [V2 清单](models/manifests/damage-two-stage-hierarchical-r50-v2.json) 对接。请勿提交权重、真实影像或运行输出。

三阶段历史基线 `d60026e`，已合入 R1、R2、R3、C1、C2、C3 三阶段模块及 C2 最新 V2 适配。已配置权重的验收机通过 253 项测试。相同环境仅用 Git 跟踪文件复测通过 252 项，跳过 1 项真实权重联测。该结果不代表已完成异机验证。详见[三阶段验收说明](docs/THREE_STAGE_ACCEPTANCE.md)及[逐步运行指南](本地运行说明.md)。

涿州雷达、光学样例和模拟路网分案例验收。现有分类评估使用真实建筑轮廓，四类宏平均 F1 为 0.4006，未达 0.60 研发目标。无人机自动推理和实际救援效果尚未验证。[查看模型评估记录](docs/c2/evaluation_v2.json)

## 接口与协作参考

第四阶段请从此分支创建自己的 feature 分支，按[协作规范](CONTRIBUTING.md)提交。下方为各阶段原有接口与开发说明，第四阶段操作以本页上方和第四阶段本机验收说明为准。


当前设计见 [v1.6 协作契约](docs/contract/README.md)、[阶段出口清单](docs/contract/STAGE_EXIT_CHECKLIST.md)和[数据条件](docs/contract/DATA_READINESS.md)。v1.6 新增接口已同步到 Python 类型、模块函数骨架和 `schemas/v2`；当前自检通过只表示接口一致，不表示洪水分析、模型训练、摄影测量和 UI 已全部实现。

三阶段依次交付：SAR 洪水与暴露统计地图 → 一个建筑结构灾损模型及逐建筑结果 → 正射影像核查、道路状态更新及核查前后路线比较。优先同事件集成；独立事件验证必须分开 event_id 展示。

## C1 第二阶段接入

C1 已在 Stage 1 集成基线上实现 v2 模型加载与灾损推理边界：C2 注册模型包加载器后，主流程校验 manifest/权重、合并推理参数、按名称和版本调用适配器，并校验逐建筑结果及 JSON/GeoPackage 产物。接入方式和错误码见 [C1 第二阶段说明](docs/contract/C1_STAGE2.md)。

## C1 第三阶段接入

C1 已提供 `run_stage3(config)` 单一入口，固定编排正射接入、人工核查导入、核查前决策、道路状态更新、核查后决策、前后比较和可选图层清单，并写出符合 v2 `PipelineRunResult` 的 `summary.json`。配置方式、产物与错误处理见 [C1 第三阶段说明](docs/contract/C1_STAGE3.md)。

合成端到端命令：

```powershell
$env:PYTHONPATH = "src;."
python -m remote_image.workflows.stage3 --config configs/c1-stage3.example.json
```

## C1 第四阶段接入

C1 新增 `run_stage4(config)`，支持 `satellite_pair`、`uav_review` 和受控 `cross_sensor_eval`。无人机模式可从已登记正射或原片重建进入，不依赖灾后卫星、模型权重或 `DamageResult`；缺少核查表时只生成模板，缺少路网/救援点时跳过决策。设计见 [C1 第四阶段说明](docs/contract/C1_STAGE4.md)。

```powershell
$env:PYTHONPATH = "src;."
python -m remote_image.workflows.stage4 --config configs/c1-stage4-uav.example.json --project-root .
```

## 设计原则

- 核心系统不绑定某一个深度学习模型、拼接软件或影像平台。
- 模块间传递带坐标与元数据的标准产物，而不是依赖某个成员的内部变量。
- 卫星影像负责区域级研判；无人机正射影像负责重点区域精查。
- 模型训练和在线推理分开。训练组交付模型包与推理适配器，主系统只调用推理接口。

## 当前模块

| 模块 | 职责 | 最低输入 | 标准输出 | 建议负责人 |
| --- | --- | --- | --- | --- |
| 数据获取 | 检索、导入灾前灾后卫星或现场影像 | 研究区、时间、传感器条件 | `RasterAsset` | 数据组 |
| 影像预处理 | 投影统一、裁剪、重采样、质量检查 | 原始影像 | 可比较影像 | 遥感预处理组 |
| 无人机正射 | 空三、正射拼接、地理定向、质量记录 | 原始航片和定位信息 | 带坐标正射影像 | 无人机组 |
| 洪水基线 | SAR 预处理后提取新增水体 | 同网格、同归一化方式的 gamma0_db 或 sigma0_db 前后影像和 FloodOptions | FloodResult、暴露统计 | R1 / R2 |
| 灾损推理 | 建筑定位与结构损毁识别 | 合适的高分光学影像和模型配置 | 逐建筑 DamageResult；不与洪水混用请求 | C2 |
| GIS 融合 | 融合建筑、人口、道路和设施 | 灾损结果与基础图层 | 区域统计与查询图层 | GIS 组 |
| 救援分析 | 可达性计算、重点排序、候选路线 | 道路、受阻信息、救援点 | 路线和优先级 | 路线组 |
| 可视化 | 图层展示、查询、导出 | 标准化结果 | 系统界面或地图服务 | 前端整合组 |

## 快速运行

首次 clone 后先以 editable 模式安装本项目，再运行示例和测试：

```powershell
python -m pip install -e .
python -m remote_image.main  # 运行 v2 契约自检
python -m unittest discover -s tests -v
python scripts/generate_contract_schemas.py --check
```

需要契约校验工具时安装开发依赖：`python -m pip install -e ".[dev]"`；GIS 与 UI 分别使用 `.[gis]`、`.[ui]`，不要求所有成员一次安装全部重型依赖。

## 接入一个新模型

模型组不应直接把 U-Net 训练代码塞进主流程。应实现 `DamageModel` 协议，并在应用启动时注册：

```python
from remote_image.core.contracts import (
    DamageModel, DamageRequest, DamageResult, InferenceOptions,
)

class MyDamageModel(DamageModel):
    name = "my_damage_model"
    version = "0.1.0"

    def predict(
        self,
        request: DamageRequest,
        options: InferenceOptions | None = None,
    ) -> DamageResult:
        # 在此执行推理，返回符合 DamageResult 契约的空间产物和元数据
        ...
```

启动时用 `register_model(name, version, adapter)` 注册已构造的适配器。通用的
`load_model(manifest_path, device)` 目前仍是待实现入口，模型组需提供与其权重格式
匹配的加载器；契约测试不会加载真实权重。

模型交付至少包括：权重或服务地址、`predict` 适配器、输入波段与分辨率要求、类别编码、预处理规则、样例输入输出、评估指标和版本号。主系统不直接依赖训练脚本。

## 无人机影像接入约定

无人机组可使用 OpenDroneMap、WebODM、Metashape、Pix4D 等工具，但向系统交付时必须统一为：带坐标的正射 GeoTIFF、覆盖范围、坐标系、像元分辨率、采集时间、定位方式和质量说明。不要只交付一张没有坐标的拼接 JPG。

原始重叠航片经成熟摄影测量工具生成正射，不要求训练拼接网络。基础验收可以导入已有正射；原片重建单独离线处理，记录实际引擎/版本。语义分割数据集不保证具备可拼接航带、定位或控制点。道路已确认阻断时排除该边，未知状态单独处理；洪水与道路相交不直接等于确认封路。

灾后无人机影像与灾前低分辨率卫星影像不应直接逐像素比较。系统应先按无人机正射影像的地理范围，从灾前高分影像或建筑轮廓中取得相同区域；若没有同尺度灾前影像，则采用灾前建筑底图加灾后无人机对象核查的路线。

## 推荐协作方式

每个模块独立分支开发，先提交可运行的模拟实现，再替换为真实算法。合并前必须提供：一份样例数据、一次可重复运行命令、标准输出文件、模块说明和最基本的测试。接口变更必须先讨论并更新 `core/contracts.py`，避免其他成员被动修改代码。

详细的目录归属、分支命名、禁止上传内容和 Pull Request 验收规则见 [CONTRIBUTING.md](CONTRIBUTING.md) 与 [GitHub 协作说明](docs/GITHUB_COLLABORATION.md)。`main` 只保存可运行版本，成员不得直接向 `main` 推送个人开发内容。契约及批准状态见 [docs/contract](docs/contract/README.md)。

