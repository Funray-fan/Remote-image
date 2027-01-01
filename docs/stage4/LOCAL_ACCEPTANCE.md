# 第四阶段本地整合验收

本机验收基线 local/stage4-integration（adbcecc），发布于 [integration/stage4](../../README.md)。R3 50f91c3、C3 004f3df（包含 R1 a9c1f3b、C1 cd55ae8）、C2 4307669。R2 沿用已集成的核查接口。保留独立分支，未合入 main。

## 运行

已有本地环境下，从仓库根目录执行以下 PowerShell 命令。启动后访问 [验收展示](http://127.0.0.1:8514/?stage=4)。脚本默认仅监听本机。若需网页处理新航片，启动时加 -OdmLauncher 指向本机 ODM 的 run.bat。

~~~powershell
./scripts/start-stage4.ps1
~~~

原始数据和运行目录受本机保管，单独克隆代码不会包含本批文件。首次建批时需要 work/flight4 下的 area.gpkg、checkpoints.csv、registered 交接包及冻结清单匹配的标准 TIFF。overview.png、centres.png 和正射验收报告.html 用于辅助展示。批次已存在时直接打开历史记录，禁止覆盖。下列命令仅在新环境准备好原件且无同名批次时执行。

~~~powershell
$env:PYTHONPATH="$PWD/src;$PWD"
.venv/Scripts/python.exe scripts/prepare_stage4_local.py
.venv/Scripts/python.exe scripts/prepare_c3_stage4_demo.py --directory work/c3_stage4_demo
~~~

## 范围与验收

- 实拍批次 helenenschacht / rtk-t01。35 张公开航片，5 点全部留出，平面 RMSE 0.147 m，最大误差 0.177 m。标准研究区有效覆盖 99.97%。原始外接矩形有效像元 70.11%，整幅未通过。仅限裁切区平面定位，禁用高程推断。该批状态 partial，正射读取、质检与覆盖均成功，未提供配套建筑、道路核查与模型预测。详见 [实拍记录](r3_delivery/T01.md)。
- 合成批次 c3_stage4_demo_uav / reviewed 与 unreachable。前者从 28 m 改为 48 m，后者新增不可达 TARGET，确认阻断穿越均为 0。和 R3 的 40 m 至 50 m 单测使用不同路网。
- 浏览器验证实拍地图、缩放、检查点、待接入页、GeoTIFF 下载及三案例切换。下载 SHA-256 与冻结清单一致。全套 pytest 311 项通过，双份 70 个契约同步。C3 页面测试等待上限已由 3 秒调整到 30 秒。
- 证据位于 work/stage4_final.log、work/edgefinal.log、work/flightpage.png 和 outputs 下各事件的 stage4 子目录。沿用 C1 的 v2 摘要字段，正射批次 stage3、卫星批次 stage2，第四阶段版本及来源查 run_manifest.json。

## 预留接口

起点为 work/flight4/stage4/request.json。复制后使用新 run_id。当前本地配置扩展了可选 check_points_path，指向同投影独立点 CSV，仅适用于已登记正射。字段为 reference_x、reference_y、measured_x、measured_y，单位米。清单记录文件摘要。缺点时精度保持未知。未更改共享契约，合入前由 C1 确认配置扩展。

|交接|配置和调用|缺失时的行为|
|---|---|---|
|R2 对象核查|同区 buildings_path 和可选 roads_path 生成模板。填报后传 review_path，调用 modules.flood.interfaces 的 ingest_review、qa_review 和 join_uav_review。路网及 rescue_points_path 齐备后才重算路线|无建筑时只读，无有效核查时无确认结论，不把模拟道路套入实拍区|
|C2 模型与评估|卫星双时相使用 model_manifest_path 或已登记的 damage_result_path。训练与评估沿用 modules.damage.interfaces 和 modules.damage.stage4.evaluate_end_to_end。跨源走 cross_sensor_eval，要求独立验证、明确授权、check_applicability 通过后再 predict_uav|无权重、缺配对、未授权或不适用均不显示虚构预测。实拍任务使用 uav_review，allow_cross_sensor_inference=false|

R2 独立真值、C2 新模型性能和灾区跨源适用性尚未验收。
