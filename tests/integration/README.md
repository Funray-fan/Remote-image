# 集成测试

`test_c1_stage2.py` 覆盖 v2 model manifest、权重哈希、模型加载器/版本注册、推理参数合并、输入适用性、结果身份和 JSON/GeoPackage 属性交接。`stage2_adapter.py` 只生成合成样例，不代表真实模型效果。

`test_c1_stage3.py` 覆盖 Stage 3 固定步骤顺序、依赖引用、正射/核查/道路更新/前后决策/比较/图层接口、失败即停和 `summary.json` 生成。测试中的适配器只生成合成文件，不代表真实灾区结果。

`test_c1_stage4.py` 覆盖 Stage 4 配置字段与路径边界、无卫星无模型核查入口、跨源授权门禁、前后决策清单和 `assemble_decision`。测试后端仅验证 C1 编排，不替代 R1/R2/R3 业务实现。

C1 维护跨模块的数据交接和阶段流水线测试。集成测试只使用 `tests/fixtures/` 中的小型样例。
