# 阶段四 R1 实测证据（随仓库提交的小型报告）

这些文件是 `feature/r1-stage4-data` 提交对应代码的真实运行输出副本，原运行产物在本地
`outputs/r1_stage4_demo/`（outputs 不入 Git）。复制到此处仅为让评审者无需本地重跑即可查看。

| 文件 | 来源与含义 |
|---|---|
| `prepare_pair_tianjin/preparation.json` | **真实数据**：天津 2023 原始 Sentinel-1 RTC VV 双时相（2023-07-24 / 2023-08-05）经 `prepare_pair` 到 EPSG:32650、10 m、2078×2222 的共同网格；`valid_pixels=4,602,549 / 4,617,316 = 0.996802`，与前期 `radar_prepared` 的 valid 计数一致（本地约 1.1 s） |
| `model_inputs/model_inputs_zhuozhou_s2_rejection.json` | **真实数据拒绝记录**：涿州 S2 10 m 光学 + 冻结 v2 模型清单 → `INPUT_INVALID`（像元 10 m 超出 `[0.1, 1.0] m`）；记录输入、规格与错误信息 |
| `registration_demo/registration_check.json + .png` | **合成自检，不是真实精度证据**：仓库合成正射 + 为演示构造的 6 个点；5 点可判读、1 点落 NoData 带无法判读；RMSE 0.173205 m、max 0.223607 m |
| `registration_demo/synthetic_checkpoints_demo.csv` | 上述合成演示点（四列，同一米制投影） |

注意：`registration_demo` 的点是为验证计算而构造的合成点，**不得**引用为任何真实案例的定位精度；
两个真实案例目前无独立检查点（缺口 G3），绝对定位精度为“未知”。

函数与参数的详细说明见 `docs/stage4/r1_delivery/01_docs/R1_STAGE4_HANDOFF.md`；主备案例与许可见
`docs/stage4/r1_delivery/01_docs/R1_STAGE4_CASES.md`、`docs/stage4/r1_delivery/02_data_manifest/r1_stage4_case_data.json`。
