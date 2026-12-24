"""Inspect one road and recompute from the same baseline on each click."""
from uuid import uuid4

import geopandas as gpd
import rasterio
import streamlit as st
from PIL import Image, ImageDraw

from app.local_input import save_upload
from remote_image.workflows.local_review import prepare_review, recalculate


def road_image(case, edge, routes=None):
    with rasterio.open(case["asset"].path) as src:
        img = Image.fromarray(src.read([1,2,3]).transpose(1,2,0))
        inv = ~src.transform
    draw = ImageDraw.Draw(img)
    def plot(line,color,width):
        draw.line([inv*xy[:2] for xy in line.coords],fill=color,width=width)
    roads = gpd.read_file(case["graph"].edges_path)
    for row in roads.itertuples():
        plot(row.geometry,"#ffdf80",2)
    for line in roads[roads.edge_id==edge].geometry:
        plot(line,"#ff3954",5)
    if routes is not None:
        for line in routes.geometry:
            plot(line,"#18e4ff",2)
    return img


def live_review(root):
    previous = st.session_state.get("optical-result")
    if not previous or previous[1] is None or previous[1].meta.parameters["pixel_only"]:
        st.info("请先在阶段二运行内置双时相样例，或使用带坐标的 GeoTIFF 完成分级。")
        return
    _,damage,post = previous
    demo = damage.meta.parameters["sample"]
    st.caption(f"已接入阶段二事件 {damage.meta.event_id} · 每次从原始路网单独重算，未知道路不参与通行。")
    uploads = []
    if demo:
        st.warning("合成影像和演示道路，仅验证计算。可选择 BC:0 并模拟阻断，观察绕行。")
    else:
        st.info("请使用同一事件的 GeoJSON。道路需预先打断交叉口，含 edge_id、status（open / blocked / unknown）、confirmation（confirmed / unconfirmed）。可选 one_way=1 表示沿线单行。点含 point_id、point_type（rescue_base / target），距路网端点不超过 50 米。")
        uploads = [st.file_uploader("道路",type=["geojson"]),st.file_uploader("救援点",type=["geojson"]),
                   st.file_uploader("可选灾后无人机 RGB 正射 GeoTIFF",type=["tif","tiff"])]
        if not all(uploads[:2]):
            return
    key = (damage.artifacts["damage_vector"],*(f.file_id if f else None for f in uploads))
    if st.session_state.get("review-key") != key:
        st.session_state.pop("review-case",None)
        st.session_state["review-key"] = key
    if st.button("登记影像并生成核查模板"):
        st.session_state.pop("review-case",None)
        try:
            folder = root/"outputs/uploads"/uuid4().hex
            folder.mkdir(parents=True)
            paths = [save_upload(f,folder,k) if f else None for f,k in zip(uploads,("roads","points","ortho"))]
            st.session_state["review-case"] = prepare_review(root,damage,post,*paths)
        except Exception as exc:
            st.error(f"核查准备失败。{exc}")
    case = st.session_state.get("review-case")
    if not case:
        return
    if case["asset"].is_substitute:
        st.warning("使用灾后卫星影像替代无人机正射。缺少独立检查点，定位精度未知。")
    st.caption(f"有效像元 {case['quality'].metrics['valid_pixel_fraction']:.1%} · 模型适用性 {case['gate'].applicability} · 未执行无人机自动推理")
    st.download_button("下载建筑和道路核查模板",case["template"].read_bytes(),"review.csv")
    if not case["roads"]:
        st.warning("当前有效范围内没有可核查的道路。")
        return
    edge = st.selectbox("核查道路",case["roads"],index=case["roads"].index("BC:0") if demo else 0)
    st.image(road_image(case,edge),caption="黄色为路网，红色为本次核查道路",width=520)
    state = st.radio("人工判读",["阻断","通行"],horizontal=True,index=0 if demo else None)
    reviewer = st.text_input("核查人",value="demo" if demo else "",key="reviewer-"+damage.meta.event_id)
    run_key = (case["folder"],edge,state,reviewer)
    if st.session_state.get("route-key") != run_key:
        st.session_state.pop("route-comparison",None)
        st.session_state["route-key"] = run_key
    if st.button("确认判读并重算路线",disabled=not state or not reviewer.strip(),type="primary"):
        try:
            st.session_state.pop("route-comparison",None)
            st.session_state["route-comparison"] = recalculate(case,edge,"blocked" if state=="阻断" else "open",reviewer)
        except Exception as exc:
            st.error(f"道路重算失败。{exc}")
    if "route-comparison" in st.session_state:
        try:
            dest,summary = st.session_state["route-comparison"]
            for col,name,label in zip(st.columns(2),("before","after"),("核查前","核查后")):
                with col:
                    routes = gpd.read_file(summary[name]["routes"]["routes_path"])
                    st.subheader(label)
                    st.image(road_image(case,edge,routes),caption="青色为候选路线",width="stretch")
                    st.metric("可达路线总长",f"{routes.length_m.sum():.1f} m" if len(routes) else "不可达")
                    st.write("不可达组合数",len(summary[name]["routes"]["unreachable_pairs"]))
                    if len(routes):
                        st.dataframe(routes[["start_id","goal_id","length_m","edge_ids"]],hide_index=True)
                    grid = gpd.read_file(summary[name]["priority"]["priority_areas_path"])
                    st.caption("1 km 重点区 · 缺失分项不参与加权")
                    st.dataframe(grid[["grid_id","score","missing_components"]],hide_index=True)
            st.caption(f"核查记录和前后对比已保存至 {dest.relative_to(root)}")
            st.download_button("下载重算记录",dest.read_bytes(),dest.name)
        except Exception as exc:
            st.error(f"道路重算失败。{exc}")
