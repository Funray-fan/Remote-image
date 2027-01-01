# 配置目录

存放可以提交的小型 JSON 或 YAML 配置。配置只能使用相对仓库根目录的路径，不得包含账号、密钥和成员个人盘符。

`c1-stage3.example.json` 是 Stage 3 的合成接口配置，使用 `remote_image.testing.stage3` 生成可复跑的占位产物，只用于验证 C1 编排，不表示真实正射、核查或救援决策效果。

`c1-stage4-uav.example.json` 是 Stage 4 无卫星正射入口的合成配置。它读取 `tests/fixtures/stage4_synthetic/` 的资产台账和正射描述，只生成待核查模板，不代表真实灾区效果。

`c1-stage4-raw.example.json` 演示原片重建入口，航片清单元信息位于 `tests/fixtures/stage4_synthetic/raw_photos/flight.csv`。实际运行还需 R3 配置 ODM 导出或受控摄影测量引擎；该样例不附带真实航片。
