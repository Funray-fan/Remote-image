"""Local inspection of the T01 real flight and separate C3 synthetic route cases."""
import hashlib
import json
import math
from pathlib import Path

import streamlit as st

from remote_image.modules.visualization.stage4 import load_stage4_case

FLIGHT = "outputs/helenenschacht/stage4/rtk-t01/summary.json"
DEMO = "outputs/c3_stage4_demo_uav/stage4"


def show_acceptance(root: Path):
    from app.stage4 import _map_and_export, _show_run

    options = {"实拍正射": FLIGHT, "模拟绕行": f"{DEMO}/reviewed/summary.json",
               "模拟断路": f"{DEMO}/unreachable/summary.json"}
    choice = st.radio("验收案例", [k for k, v in options.items() if (root/v).is_file()],
                      horizontal=True, label_visibility="collapsed", key="stage4-demo")
    if choice != "实拍正射":
        st.info("合成救援演练 · 建筑、人员核查及道路状态均为模拟数据，与实拍航次分开。")
        _show_run(root, root/options[choice])
        return

    try:
        case = load_stage4_case(root/FLIGHT, root)
        source = root/"work/flight4"
        manifest = json.loads((root/"data/manifests/r3_stage4_helenenschacht.json").read_text("utf8"))
        asset = case.imagery["orthomosaic_asset"]
        qa = case.reports["orthophoto_quality"]["metrics"]
        coverage = case.reports["ortho_coverage"]["metrics"]
        points = manifest["observations"]
        errors = [math.dist(row["reference_xy"], row["measured_xy"]) for row in points]
        rms = math.sqrt(sum(e*e for e in errors)/len(errors))
        digest = hashlib.sha256(asset.path.read_bytes()).hexdigest()
        if (case.run.status == "failed" or digest != manifest["products"][1]["sha256"]
                or not math.isclose(rms, qa["horizontal_rmse_m"], abs_tol=1e-6)
                or qa["unique_checkpoints"] != len(points)):
            raise ValueError("正射文件或检查点指标与验收清单不一致")
        handle, notices = case.map(root, "input")
    except (KeyError, OSError, ValueError, TypeError) as exc:
        st.error(f"实拍批次无法复核，请核对本地交付文件。{exc}")
        return

    st.markdown("**Helenenschacht · 奥地利**　/　2022 年 5 月 25 日　/　Autel EVO II Pro RTK　/　公开实拍，非灾区")
    cols = st.columns(4)
    photo_count = sum(i["file"].endswith(".JPG") for i in manifest["inputs"])
    cols[0].metric("重建航片", f"{photo_count} 张")
    cols[1].metric("研究区有效覆盖", f"{coverage['valid_ratio']:.2%}")
    cols[2].metric("平面 RMSE", f"{rms:.3f} m")
    cols[3].metric("最大平面误差", f"{max(errors):.3f} m")
    st.caption("35 × 47 米裁切区　·　像元约 1.5 厘米　·　5 个地面点全部留出　·　仅检验水平位置")
    left, right = st.columns([1.65, 1])
    with left:
        for notice in notices:
            st.warning(notice)
        layers = {layer.id: layer for layer in handle.state.layers}
        visible = [code for code, layer in layers.items() if layer.kind == "raster"]
        if not visible:
            st.error("该批次缺少已登记正射图层。")
            return
        _map_and_export(case, handle, layers, visible, "t01", "input")
    with right:
        tab, check, pending = st.tabs(["范围", "检查点", "待接入"])
        with tab:
            if (source/"overview.png").is_file():
                st.image(str(source/"overview.png"), width="stretch")
            st.caption("青框为验收区，黄圈为地面点。整幅有效像元仅 70.11%，未达到 80%。外围林冠有拉伸，高程未通过验证。")
        with check:
            st.dataframe([{"点号": f"CP {row['id']}", "东向偏差 m": round(row["measured_xy"][0]-row["reference_xy"][0],3),
                           "北向偏差 m": round(row["measured_xy"][1]-row["reference_xy"][1],3),
                           "平面误差 m": round(err,3)} for row,err in zip(points,errors)], hide_index=True)
            if (source/"centres.png").is_file():
                st.image(str(source/"centres.png"), width="stretch")
            st.caption("青色十字表示正射量测位置。5 点均未参与解算，平面 RMSE 目标为 1 米以内。")
        with pending:
            st.markdown("**R2 · 人工核查**")
            st.write("本区缺少同事件建筑底图和核查证据，不生成建筑结论。补齐底图后可从新任务生成模板，再以新批次导入核查表。")
            st.markdown("**C2 · 灾损模型**")
            st.write("本批没有配对灾前影像与跨源验证，未调用模型。待新模型清单、独立评估及适用性检查通过后再授权推理。")
            st.caption("查看模拟绕行与断路可验证路线接口。")
    st.info("本批仅执行正射质检与预览。未进行灾损预测、人工判读或真实路线推荐。")
    with st.expander("数据来源与交接文件"):
        st.markdown(f"[公开数据集]({manifest['source']})　·　{manifest['engine']}　·　{asset.coordinate_reference_system}")
        st.code("work/flight4/stage4/request.json")
        st.caption("复跑请复制配置并修改 run_id，避免覆盖本批结果。")
        st.download_button("下载标准正射 GeoTIFF", asset.path.read_bytes(), "helenenschacht.tif", "image/tiff")
        if (source/"正射验收报告.html").is_file():
            st.download_button("下载实拍验收报告", (source/"正射验收报告.html").read_bytes(), "T01.html", "text/html")
        st.json(json.loads((root/FLIGHT).read_text(encoding="utf8")), expanded=False)
