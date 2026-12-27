"""Review local predictions without changing model artifacts."""
import json
from datetime import datetime, timezone
from uuid import uuid4

import geopandas as gpd
import pandas as pd
import rasterio
import streamlit as st
from PIL import Image, ImageDraw
from rasterio.windows import Window, from_bounds

from remote_image.modules.visualization.stage2 import DAMAGE_CLASSES

LABELS = {k:v[0] for k,v in DAMAGE_CLASSES.items()}
FOCUS = {"major-damage","destroyed","un-classified"}


def history(root):
    local = root/"outputs/local"
    entries = {}
    for path in sorted(local.glob("*/*/stage2/damage_result.json"),key=lambda p:p.stat().st_mtime,reverse=True):
        folder = path.parents[2]
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            params = data["meta"]["parameters"]
            if params["sample"]:
                continue
            if params["pixel_only"]:
                pair = (folder/"0.tif",folder/"1.tif")
            else:
                source = json.loads((folder/"inputs.json").read_text(encoding="utf-8"))
                pair = tuple(root/source[k] for k in ("pre","post"))
            paths = (*pair,path.parent/"damage_vector.gpkg")
            if not all(p.is_file() and p.resolve().is_relative_to((root/"outputs").resolve()) for p in paths):
                continue
            entries[path.parent] = (pair, data)
        except (OSError,ValueError,TypeError,KeyError):
            continue
    return entries


def crop(path, geometry):
    with rasterio.open(path) as src:
        bounds = from_bounds(*geometry.bounds,transform=src.transform)
        size = max(96,int(max(bounds.width,bounds.height)*2.2))
        win = Window(int(bounds.col_off+(bounds.width-size)/2),int(bounds.row_off+(bounds.height-size)/2),size,size)
        img = Image.fromarray(src.read([1,2,3],window=win,boundless=True,out_shape=(3,420,420)).transpose(1,2,0))
        inv = ~src.window_transform(win)
    draw = ImageDraw.Draw(img)
    for poly in getattr(geometry,"geoms",[geometry]):
        xy = [tuple(v*420/size for v in (inv*pt[:2])) for pt in poly.exterior.coords]
        draw.line(xy,fill="#ffcf21",width=2)
    return img


def save_verdict(folder,building,reviewer,verdict,notes):
    if not reviewer.strip() or verdict not in [*LABELS.values(),"无法判断","非建筑"]:
        raise ValueError("请填写核查人并选择结论")
    log = folder/"manual_reviews"
    log.mkdir(exist_ok=True)
    now = datetime.now(timezone.utc)
    record = dict(building_id=building,reviewer=reviewer.strip(),decision=verdict,
                  note=notes.strip(),time=now.isoformat())
    target = log/(now.strftime("%Y%m%d%H%M%S%f")+uuid4().hex+".json")
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(record,ensure_ascii=False),encoding="utf-8")
    temp.replace(target)


def review_history(folder):
    return [json.loads(path.read_text(encoding="utf-8"))
            for path in sorted((folder / "manual_reviews").glob("*.json"))]


def records(folder):
    return {row["building_id"]: row for row in review_history(folder)}


def queue(frame,latest):
    result = frame[["building_id","damage_class","confidence"]].copy()
    result["building_id"] = result.building_id.astype(str)
    result["focus"] = result.damage_class.isin(FOCUS)
    result["prediction"] = result.damage_class.map(LABELS)
    for field in ("decision","reviewer","note","time"):
        result[field] = [latest.get(k,{}).get(field,"") for k in result.building_id]
    return result.sort_values(["focus","confidence"],ascending=[False,True])


def csv_bytes(table):
    # Prevent notes, reviewer names or uploaded IDs becoming spreadsheet formulas.
    def safe(v):
        return "'"+v if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@")) else v
    return table.apply(lambda col:col.map(safe)).to_csv(index=False).encode("utf-8-sig")


def show(root):
    st.subheader("逐栋复核")
    cases = history(root)
    if not cases:
        st.info("未找到可配对的历史影像，请先运行本地双时相识别。")
        return
    def label(folder):
        data = cases[folder][1]["meta"]
        return f"{data['created_at'][:10]}  /  {data['parameters']['building_count']} 个候选  /  {folder.parents[1].name}"
    folder = st.selectbox("本机推理记录",list(cases),format_func=label)
    pair,data = cases[folder]
    frame = gpd.read_file(folder/"damage_vector.gpkg")
    latest = records(folder)
    table = queue(frame,latest)
    key = folder.parents[1].name
    for col,(code,title) in zip(st.columns(5),LABELS.items()):
        col.metric(title,int((table.damage_class==code).sum()))
    st.caption("以上为模型预测。优先复核重度、完全损毁和未分类，再抽查其他等级。黑色补边表示影像范围外。")
    focus = table[table.focus]
    st.progress(float(table.decision.ne("").mean()),text=f"已复核 {table.decision.ne('').sum()} / {len(table)}　优先复核剩余 {focus.decision.eq('').sum()} / {len(focus)}")
    subset = st.radio("对象范围",["优先复核","全部待核查","全部对象","已复核"],horizontal=True,
                      index=0 if len(focus) else 2,key="scope-"+key)
    selected = {"优先复核":focus[focus.decision==""],"全部待核查":table[table.decision==""],
                "全部对象":table,"已复核":table[table.decision!=""]}[subset]
    if len(selected):
        building = st.selectbox("建筑编号",selected.building_id.tolist(),key="building-"+key)
        geom = frame[frame.building_id.astype(str)==building].geometry.iloc[0]
        cols = st.columns([1,1,1])
        for col,path,title in zip(cols,pair,("灾前","灾后")):
            col.image(crop(path,geom),caption=title+"　黄色为候选轮廓",width="stretch")
        with cols[2]:
            if building in latest:
                st.write("上次判读",latest[building]["decision"])
            reviewer = st.text_input("核查人",key="reviewer-optical")
            with st.form(f"{key}-{building}"):
                verdict = st.selectbox("人工判读",[*LABELS.values(),"无法判断","非建筑"],index=None)
                notes = st.text_input("判断依据或疑点")
                if st.form_submit_button("保存判读",type="primary"):
                    try:
                        save_verdict(folder,building,reviewer,verdict,notes)
                        st.rerun()
                    except ValueError as e:
                        st.error(str(e))
            with st.expander("查看模型预测"):
                pred = selected[selected.building_id==building].iloc[0]
                st.write(pred.prediction, round(pred.confidence,3))
    else:
        st.info("当前筛选下没有对象，可切换到全部对象查看。")
    export = table.drop(columns=["damage_class"]).rename(columns=dict(building_id="对象编号",prediction="原始预测",
        confidence="置信度",focus="优先复核",decision="人工判读",reviewer="核查人",note="依据",time="判读时间"))
    export.insert(0,"批次",key)
    st.download_button("下载完整复核表",csv_bytes(export),f"review-{key}.csv","text/csv")
    st.caption("判读按批次独立留存，导出每栋最新一条。记录仅供复核，不覆盖模型预测，不能单独用于计算漏检率。")
    with st.expander("查看全部记录"):
        st.dataframe(export,hide_index=True)
