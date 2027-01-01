"""Local uploads are isolated per run. Never reuse predictions for changed files."""
import json
from pathlib import Path
from uuid import uuid4

import streamlit as st
from remote_image.modules.visualization.stage2 import DAMAGE_CLASSES


def save_upload(upload, folder, name):
    path = folder/(name+Path(upload.name).suffix.lower())
    path.write_bytes(upload.getbuffer())
    return path


def preview(upload):
    from PIL import Image
    from remote_image.workflows.local_optical import check_size
    with Image.open(upload) as im:
        check_size(*im.size)
        st.image(im.convert("RGB"), caption=f"{upload.name} · {im.width} × {im.height}", width="stretch")


def optical(root):
    import geopandas as gpd
    from remote_image.workflows.local_optical import run_pair, overlay
    st.subheader("本地影像测试")
    st.caption("C2 · ResNet50 双时相模型 · 本机 CPU 推理。单张可预览，分级需要同一地区、同尺寸、已配准的灾前和灾后卫星 RGB 影像。")
    sample = st.checkbox("使用内置双时相样例和建筑轮廓", value=False)
    resolution, footprints, flood = .5, None, None
    if sample:
        folder = root/"tests/fixtures/c2_acceptance"
        pre, post = folder/"pre_event.tif", folder/"post_event.tif"
        footprints = folder/"buildings.geojson"
        st.warning("合成影像、给定轮廓，运行真实权重。仅用于复现测试。")
        key = ("sample",)
    else:
        cols = st.columns(2)
        files = []
        for col,name in zip(cols,("灾前影像","灾后影像")):
            with col:
                upload = st.file_uploader(name,type=["png","jpg","jpeg","tif","tiff"])
                files.append(upload)
                if upload:
                    try:
                        preview(upload)
                    except Exception as exc:
                        st.error(f"无法预览，请检查图像格式和尺寸。{exc}")
                        return
        pre,post = files
        if not pre or not post:
            st.session_state.pop("optical-result",None)
            st.info("请选择两张影像。支持每边 32–4096 像素的 8 位 RGB 图片，推荐 1024 × 1024。")
            return
        source = st.selectbox("两张影像的真实来源", ["未知来源", "卫星双时相", "无人机或混合来源"])
        if source != "卫星双时相":
            st.session_state.pop("optical-result", None)
            st.info("当前来源可预览。无人机或跨源材料请从第四阶段的无人机入口提交登记任务。")
            return
        if pre.getbuffer() == post.getbuffer():
            st.session_state.pop("optical-result",None)
            st.error("两份文件内容相同，请检查灾前和灾后选择。")
            return
        if Path(post.name).suffix.lower() in (".tif",".tiff"):
            cases = sorted(root.glob("outputs/*/stage1/integrated/*/layer_manifest.json"),reverse=True)
            cases = [p for p in cases if (p.parent/"run_status.json").is_file()
                     and json.loads((p.parent/"run_status.json").read_text(encoding="utf-8")).get("status")=="complete"
                     and not json.loads(p.read_text(encoding="utf-8")).get("synthetic")]
            flood = st.selectbox("关联阶段一洪水事件（仅限确认同一灾害、同一地区）",[None,*cases],
                format_func=lambda p: f"{p.parents[3].name} · {p.parent.name}" if p else "不关联")
            footprints = st.file_uploader("可选建筑轮廓（GeoJSON，建议含 building_id）",type=["geojson"])
        else:
            resolution = st.number_input("影像地面分辨率（米/像素）",.1,1.,.5,.05)
            st.warning("请按来源填写分辨率。普通图片只使用局部坐标，不能用于地理叠加或路线分析。")
        if not footprints:
            st.caption("自动定位建筑候选，再逐个分级。相邻建筑可能合并，漏检不代表无损毁。")
        key = tuple(f.file_id if f else None for f in (pre,post,footprints))+(resolution,flood)
    if st.session_state.get("optical-key") != key:
        st.session_state.pop("optical-result",None)
        st.session_state["optical-key"] = key
    if st.button("运行建筑灾损识别",type="primary"):
        st.session_state.pop("optical-result",None)
        try:
            with st.spinner("校验输入和权重，正在本机推理…"):
                if not sample:
                    folder = root/"outputs/uploads"/uuid4().hex
                    folder.mkdir(parents=True)
                    pre,post = save_upload(pre,folder,"pre"),save_upload(post,folder,"post")
                    if footprints:
                        footprints = save_upload(footprints,folder,"buildings")
                out,result = run_pair(root,pre,post,resolution,footprints,sample,flood)
                st.session_state["optical-result"] = out,result,post
        except Exception as exc:
            st.error(f"识别失败，请核对影像和模型。{exc}")
    if "optical-result" not in st.session_state:
        return
    out,result,post = st.session_state["optical-result"]
    if result is None:
        st.warning("未检测到符合阈值的建筑候选。不能据此判定没有损毁。")
        return
    frame = gpd.read_file(result.artifacts["damage_vector"])
    st.success(f"模型推理完成 · {len(frame)} 个建筑对象")
    if not result.meta.parameters["sample"]:
        st.info("在侧栏选择「逐栋复核」，对照灾前灾后局部影像并保存人工判读。")
    st.caption("轮廓颜色表示模型预测。置信度不是准确率，结果需要人工复核。")
    st.markdown("　".join(f'<span style="color:{color}">■ {label}</span>' for label,color in DAMAGE_CLASSES.values()),unsafe_allow_html=True)
    st.image(overlay(post,frame,DAMAGE_CLASSES,result.meta.parameters["resolution_m"][0]),width="stretch")
    table = frame[["building_id","damage_class","confidence"]].copy()
    table["damage_class"] = table.damage_class.map(lambda code:DAMAGE_CLASSES[code][0])
    table.columns = ["建筑编号","预测等级","置信度"]
    if (out/"flood_context.json").is_file():
        context = json.loads((out/"flood_context.json").read_text(encoding="utf-8"))
        table["阶段一水体"] = table["建筑编号"].map(context)
        st.caption("按建筑代表点查询阶段一水体候选，仅作背景参考，不修改损毁等级或道路状态。")
    st.dataframe(table, hide_index=True)
    st.download_button("下载逐建筑结果",table.to_csv(index=False).encode("utf-8-sig"),"damage.csv")
    st.caption(f"本机输出 · {out.relative_to(root)}")
    if not result.meta.parameters["pixel_only"]:
        st.info("阶段三选择「道路核查与重算」可继续使用本次结果。")
