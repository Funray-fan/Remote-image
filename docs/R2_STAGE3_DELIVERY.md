# R2 第三阶段：人工核查与道路状态交接

## 已实现的工作

`src/remote_image/modules/flood/interfaces.py` 的四个第三阶段接口已接通：

1. `create_review_layer` 从正射影像有效像元覆盖的建筑、道路中抽样。默认最多抽 180 栋建筑、30 条道路；参数上限分别是 200、50。使用固定随机种子和 4×4 空间格网，输出 `review_template.csv` 与同名 `.manifest.json`。CSV 中所有对象都是 `pending`、`unconfirmed`，没有自动填入损毁或通行结论。
2. 人员在 CSV 中填写判读结果，再由 `ingest_review` 导入。它检查事件、对象集合、字段、人员、时间及状态的一致性。`reviewed` 行必须有结论、带时区的时间和证据地址；`cannot_determine` 不得被当成确认结果。
3. `qa_review` 对照正射有效像元和原始几何检查坐标、对象 ID、捕捉距离、重复项、过期记录、证据文件或 URL。输出符合 `ReviewQAReport` 契约的 `review_qa.json`，逐项疑点另存 `review_issues.json`。`pending` 和 `cannot_determine` 属于保留的不确定性，报告为 `warning`；错误记录导致 `fail`。
4. `join_uav_review` 重新运行 QA；失败即停止关联。通过后输出 `review_result.gpkg`、`road_state_updates.gpkg`。只有人工确认、状态为 `open` 或 `blocked` 且未过期的道路记录进入道路更新层。`ReviewResult.artifacts` 同时提供 C1 使用的 `review_result` 和 R3 使用的 `road_state_updates`。

## 使用顺序

先准备同一米制投影坐标系下的正射 GeoTIFF、建筑图层和道路图层。建筑必须有唯一 `building_id`，道路必须有唯一 `edge_id` 或 `road_id`。建议建筑层增加统一的 `study_area_id`，以便结果与 C1 的事件配置一致；没有该字段时，结果会标为 `unknown`，不能直接通过 C1 的研究区校验。

```python
from datetime import datetime, timezone
from pathlib import Path
from remote_image.core.contracts import RasterAsset, ReviewSpec
from remote_image.modules.flood.interfaces import (
    create_review_layer, ingest_review, qa_review, join_uav_review,
)

ortho = RasterAsset(
    asset_id="event-ortho", path=Path("data/ortho.tif"), acquired_at=None,
    source="orthomosaic register", coordinate_reference_system="EPSG:32650",
    source_type="uav_orthomosaic",
)
buildings = Path("data/buildings.gpkg")
roads = Path("data/roads.gpkg")
template = create_review_layer(
    ortho, buildings, roads, ReviewSpec("event-id", datetime.now(timezone.utc)),
    Path("outputs/event-id/stage3/review_template.csv"),
)

# 到此暂停，交给人员查看正射与对象、填写 CSV，保留同目录的 manifest。
review = ingest_review(template.template_path, "event-id", "reviewer-001")
qa = qa_review(review, ortho, buildings, roads, snap_tolerance_m=2.0)
if qa.status != "fail":
    result = join_uav_review(buildings, roads, review, 2.0, Path("outputs/event-id/stage3"))
```

CSV 中 `x/y` 是米制投影坐标；`review_status` 填 `reviewed`、`cannot_determine` 或保留 `pending`。建筑判读填 `damage_class`，道路判读填 `road_status`；证据填相对于 CSV 所在目录的文件路径、绝对路径，或 HTTP(S) URL。`reviewed_at`、`expires_at` 使用带时区的 ISO 8601 格式，例如 `2026-12-13T10:30:00+08:00`。确认道路通行或阻断时填 `confirmation=confirmed`。不能判断就填 `cannot_determine`，不要推测。

R3 调用 `update_road_states(base_states, result, as_of, output_path)` 接收更新层。道路层 ID 需对应 R3 路网的 `edge_id` 或 `source_edge_id`。R3 仍会复核事件、时间、证据和旧记录。示例影像或合成判读只能验流程，不能写成真实灾区精度或现场核查结论。

## 验证和边界

运行 `python -m pytest tests/unit/r2/test_stage3_review.py tests/unit/r3/test_stage3.py -q`。测试覆盖空白模板、确定性抽样、人工确认道路交接 R3，以及过期记录拒绝。真实案例还需要正射影像、建筑/道路矢量、判读人、证据和定位质量记录；目前仓库中的模拟数据不替代这些材料。此模块检查证据地址形式及本地文件存在性，但 HTTP(S) 链接的内容与影像真实性仍需人工核验。采样只针对有效像元内的对象代表点，不代表所有对象均可清楚判读；现场仍可保留未知。
