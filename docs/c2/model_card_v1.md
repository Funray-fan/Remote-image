# C2 damage model card v1

## 模型组成

- 建筑定位：ResNet50-UNet。
- 双时相：灾前、灾后特征和绝对差值融合。
- 损伤等级：建筑裁剪级分层分类器。
- 输入：RGB 三通道、ImageNet 归一化。
- 等级：no-damage、minor-damage、major-damage、destroyed。
- 无效或低置信结果：un-classified。

## 数据划分

训练、验证、测试按灾害事件隔离。

```text
test events:
midwest-flooding
palu-tsunami
```

## 评价口径

- 定位指标为像素级 building foreground F1。
- 损伤指标以建筑级真实 footprint 为评价单位。
- 当前指标不包含端到端 footprint 预测误差。

## 已知限制

- 轻损、重损分类能力不足。
- 测试集类别比例和训练事件差异较大。
- 不适用于低分辨率 Landsat 或 Sentinel-2 单栋建筑分级。
- 模型权重存放在受控共享存储，不进入 Git。
