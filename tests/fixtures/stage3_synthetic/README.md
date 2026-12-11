# 阶段三 R1 合成正射样例

本目录数据由 `scripts/generate_stage3_ortho_fixture.py` 生成，**不是真实灾区正射**，
只用于验证 R1 的正射登记、裁切、CRS 转换、有效范围与错误路径。

| 文件 | 用途 |
|---|---|
| `ortho_source.tif` | EPSG:32650、0.1 m、RGB uint8、含 NoData 带的合成正射 |
| `study_area.geojson` | EPSG:4326 研究区，位于正射内部并留边距 |
| `study_area_outside.geojson` | 与正射不重叠的研究区，用于错误路径 |
| `ortho_no_crs.tif` | 无 CRS 的栅格，登记必须被拒绝 |

登记时须声明 `source_type=uav_orthomosaic` 且 `is_substitute=true`，
不得据此宣称真实灾区精度。
