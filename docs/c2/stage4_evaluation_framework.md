# C2 第四阶段：接口与基线评价框架

## 当前范围

本分支在 `integration/stage3` 基线上实现第四阶段的离线接口和基线评价框架，
不把示例数据或旧模型成绩冒充新的独立测试结果。

已完成：

- `build_dataset(manifest)`：冻结 train/val/test 划分，拒绝样本 ID 重复，
  检查 event、group、scene、image-pair 跨划分泄漏，并拒绝完全相同的输入样本组合。
- `audit_dataset` / `write_dataset_audit`：另写交叉检查报告和事件隔离清单。
- `evaluate_model(artifact, split)`：读取冻结划分的给定轮廓分类预测，生成 v2
  `EvaluationReport`。
- `evaluate_end_to_end(artifact, split, output_dir, iou_threshold=0.5)`：
  对自动定位对象做一对一最大匹配，写出 v2 报告、`matches.csv` 和 `misses.svg`。
- `train_model(dataset, config)`：按冻结 train/val 训练分层分类器，
  不读取 test；支持 baseline、class_weight、balanced_sampling 三个隔离实验。
- `package_model(...)`：创建不可变版本目录，复制权重、评估和报告证据，
  生成可由 C1 校验的 v2 `ModelManifest`。
- `predict(request, options)`：按请求精确解析模型版本，可选先调用现有
  `local_optical.locate` 生成候选，再调用实际分层推理适配器。
- 指标核心：支持 bbox 或 Shapely 多边形；零分母逐类 F1 写 `null`；
  错误类别同时计真实类 FN 和预测类 FP；`un-classified` 保留。

仍受外部材料阻塞：

- R2 尚未发布第四阶段分支、冻结独立标注区、标注规则或事件划分。
- R1 的公开分支提供标准输入代码和数据清单，但真实大影像不在 Git。
- 因此当前不能产生新的真实测试精度，也不能填写达标结论。

## 预测文件布局

`evaluate_model` 和 `evaluate_end_to_end` 从数据集清单旁的固定目录读取
**冻结后的模型输出**，不在此处重新加载权重：

```text
<DatasetManifest 所在目录>/
  predictions/
    <model_name>/
      <model_version>/
        <split>/
          <sample_id>.csv       # 给定轮廓分类
          <sample_id>.json      # 端到端对象
```

给定轮廓分类 CSV 至少包含：

```text
building_id,damage_class
```

端到端 JSON 可以是以下形式之一：

```json
{
  "objects": [
    {
      "object_id": "b1",
      "damage_class": "major-damage",
      "bbox": [xmin, ymin, xmax, ymax]
    }
  ]
}
```

也可以直接使用带 `properties.object_id`、`properties.damage_class` 的 GeoJSON
`FeatureCollection`。多边形 IoU 需要安装 Shapely；无 Shapely 时使用四值 bbox。
原始 PNG mask 或 GeoTIFF 由模型运行适配器先转换为该对象级文件。

## 评价口径

必须分别报告：

1. 自动定位指标；
2. 给定真实轮廓的分类指标；
3. 自动定位后分级的端到端指标。

端到端匹配规则：

- 仅在同一影像样本内匹配，不跨影像匹配；
- 一对一匹配先最大化匹配数，再最大化总 IoU；
- 主结果阈值为 `IoU >= 0.50`；
- 几何匹配且类别一致才算 TP；
- 错类匹配给真实类记 FN，给预测类记 FP；
- 未匹配预测记 FP，漏掉真值记 FN；
- 逐类 `F1 = 2TP / (2TP + FP + FN)`；分母为零时为 `NA/null`；
- 四类真实标注不完整时，四类宏平均不能签认。

混淆矩阵只表示几何已匹配对象的类别对应关系；定位漏检、误检和错类总量同时写入
`metrics`，`matches.csv` 保存逐对象证据。

## 复跑

```powershell
$env:PYTHONPATH = "$PWD\src"
python -m unittest tests.unit.c2.test_c2_stage4_dataset -v
python -m unittest tests.unit.c2.test_c2_stage4_evaluation -v
```

独立 CLI：

```powershell
python scripts\c2_stage4_evaluate.py build-dataset `
  --manifest path\to\dataset_manifest.json `
  --output-dir outputs\c2\dataset-audit

python scripts\c2_stage4_evaluate.py evaluate-footprints `
  --labels labels.csv --predictions predictions.csv `
  --model-name baseline --model-version frozen `
  --dataset-name xBD --dataset-version frozen `
  --split test --output-dir outputs\c2\footprint

python scripts\c2_stage4_evaluate.py evaluate-end-to-end `
  --labels truth.geojson --predictions predictions.geojson `
  --model-name baseline --model-version frozen `
  --dataset-name xBD --dataset-version frozen `
  --split test --iou-threshold 0.5 `
  --output-dir outputs\c2\end-to-end
```

## 下一步

待 R2 交付冻结独立标注区后：

1. 用 `build_dataset` 固化事件划分和交叉检查报告；
2. 让冻结模型分别生成给定轮廓和端到端预测 sidecar；
3. 先只在验证集选模型、阈值和困难样本；
4. 冻结测试集后各运行一次基线、类别加权和平衡采样；
5. 由 C1 独立复跑，由 R2 按对象编号复核错例。

## 预备精度训练

`scripts/c2_prepare_xbd_provisional.py` 可从本机 xBD PNG mask 提取连通域，
生成本地临时训练清单。该清单只用于流程和预备精度实验：

- 训练影像 1,967、验证 440、测试 392；
- 当前事件隔离与旧基线一致；
- 临时建筑数约为训练 58,393、验证 31,941、测试 16,670；
- 连通域可能合并相邻同类建筑，**不是 R2 独立标注，不得用于最终签收**。

训练入口：

```powershell
python scripts\c2_stage4_train.py `
  --dataset-manifest outputs\c2_provisional\xbd\dataset_manifest.json `
  --strategy baseline `
  --output-dir outputs\c2_training\baseline-v1 `
  --base-checkpoint path\to\released\model.pt `
  --epochs 1 --batch-size 2 --device cuda
```

三个策略必须分别写入独立目录：

1. `baseline`：均匀采样、无类别权重；
2. `class_weight`：均匀采样、逆频率损失权重；
3. `balanced_sampling`：按事件和类别平衡采样、无额外损失权重。

训练代码不读取 test。当前工作站已确认有 GTX 1650 4 GB，但 Python 环境尚未安装
PyTorch；完成依赖安装后才能运行真实训练步。训练报告始终标记为 `provisional`，
最终结果仍需冻结模型后在独立 test 上分别做给定轮廓和端到端评价。

`scripts/c2_stage4_train.py --check-data-only` 可在不安装 PyTorch 时检查清单、
事件和类别数量；本机已经通过该检查。
