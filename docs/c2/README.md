# C2 建筑灾损模块

本目录只保存模型运行、推理适配、评估、打包、配置和测试代码。

大型权重、原始影像、训练日志和输出目录不进入 Git。

## 当前模型

```text
建筑定位：
DamageResNetUNetMultiTask
ResNet50 + U-Net，双时相特征和绝对差值融合

损伤等级：
HierarchicalBuildingDamageClassifier
建筑 footprint 裁剪
9 通道 ResNet50
res3/res4/res5 多尺度特征
无损/有损二分类 + 轻损/重损/毁坏三分类
```

## 当前独立 test 指标

```text
Localization F1:       0.7564
Building Accuracy:     0.8325
Macro F1 damage4:      0.4006
```

损伤等级评价使用已知建筑 footprint。

## 运行测试

```powershell
$env:PYTHONPATH = "$PWD\src"
python -m unittest discover -s tests/unit/c2 -p "test_*.py" -v
```

## 阶段三无人机门禁

`remote_image.modules.damage.check_applicability(manifest, asset)` 按传感器、
波段、分辨率和时相生成 v2 `ApplicabilityReport`。
`predict_uav(request, options)` 只在报告明确为 `applicable` 时调用阶段二模型；
不适用或无法验证时在推理前终止。替代样例会保留 `is_substitute=true` 和
精度免责声明。详见 [阶段三适用性门禁](stage3_uav_applicability.md)。

## 阶段四接口与基线评价

数据隔离检查、给定轮廓评价、端到端一对一匹配与漏检证据输出见
[阶段四接口与基线评价框架](stage4_evaluation_framework.md)。
真实 R2 冻结标注未到位前，不生成或宣称新的实测精度。
