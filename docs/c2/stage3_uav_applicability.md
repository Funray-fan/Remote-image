# 阶段三 C2 无人机适用性门禁

阶段三不把阶段二训练域外的无人机影像直接送入模型。`check_applicability`
先检查传感器、波段、像元分辨率和采集时间，生成 v2
`ApplicabilityReport`。`predict_uav` 仅在报告为 `applicable` 时调用阶段二
模型运行时；`not_applicable` 和 `unknown` 都会在推理前终止。

## 判定规则

- 传感器：影像 `source_type` 或 `source` 必须与模型 `input_spec.sensors`
  明确匹配。`satellite` 与 `uav_orthomosaic` 不互相替代。
- 波段：模型要求的波段必须全部存在，按名称比较，不假设 RGB 通道顺序。
- 分辨率：`pixel_size_m` 必须位于模型的
  `pixel_size_min_m..pixel_size_max_m`；缺失时记为未知并禁用推理。
- 时相：采集时间必须带时区且不能晚于当前时间；存在灾前影像时，还检查
  灾前时间不晚于灾后时间。
- 替代数据：`is_substitute=true` 会写入警告，表示只能验证系统流程，不能
  宣称真实灾区精度。

公开的模型清单没有声明训练时相窗口，因此当前时相检查只验证元数据完整性
和灾前/灾后先后关系，不声称训练域时相完全一致。

## 调用

```python
from remote_image.modules.damage.interfaces import (
    check_applicability,
    predict_uav,
)

report = check_applicability(manifest, request.post_event)
if report.applicability == "applicable":
    result = predict_uav(request, options, manifest=manifest)
```

`predict_uav(request, options)` 也可以使用
`register_uav_manifest(manifest)` 预先登记清单，或从
`models/manifests/*.json` 按请求中的模型名称和版本解析。

推理成功后，`uav_applicability.json` 写到结果 `metadata.json` 同目录，并在
`DamageResult.meta.parameters.uav_applicability` 中记录门禁结论。若
`is_substitute=true`，结果元数据明确保留替代数据限制。
