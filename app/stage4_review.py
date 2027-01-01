"""Independent, blind review of aligned satellite pairs in a Stage 4 batch."""

from pathlib import Path

import streamlit as st

from app.object_review import LABELS, csv_bytes, review_history, save_verdict
from remote_image.modules.visualization.interfaces import query_feature, show_building_detail


@st.cache_data(show_spinner=False, max_entries=64)
def _crops(pre: Path, post: Path, geometry: dict, versions: tuple[int, int]):
    import numpy as np
    import rasterio
    from PIL import Image, ImageDraw
    from rasterio.warp import transform_geom
    from rasterio.windows import Window
    from shapely.geometry import shape

    with rasterio.open(pre) as source:
        local = shape(transform_geom("EPSG:4326", source.crs, geometry))
        west, south, east, north = local.bounds
        inverse = ~source.transform
        corners = [inverse * (x, y) for x in (west, east) for y in (south, north)]
        xs, ys = zip(*corners)
        side = max(32, round(max(max(xs) - min(xs), max(ys) - min(ys)) * 2.2))
        window = Window(round((min(xs) + max(xs) - side) / 2),
                        round((min(ys) + max(ys) - side) / 2), side, side)
        view_transform = ~source.window_transform(window)

    output = []
    for path in (pre, post):
        with rasterio.open(path) as src:
            indexes = (1, 2, 3) if src.count >= 3 else (1,)
            size = 400
            array = src.read(indexes, window=window, boundless=True, masked=True,
                             out_shape=(len(indexes), size, size))
            if array.dtype != np.uint8:
                array = array.astype(float)
                data = array.compressed()
                if data.size:
                    low, high = np.percentile(data, (2, 98))
                    array = ((array - low) * 255 / max(float(high - low), 1e-9)).clip(0, 255)
            pixels = array.filled(0).astype("uint8").transpose(1, 2, 0)
            if len(indexes) == 1:
                pixels = np.repeat(pixels, 3, axis=2)
        image = Image.fromarray(pixels)
        draw = ImageDraw.Draw(image)
        polygons = local.geoms if local.geom_type == "MultiPolygon" else (local,)
        for polygon in polygons:
            if polygon.geom_type == "Polygon":
                points = [tuple(v * size / side for v in (view_transform * coord[:2]))
                          for coord in polygon.exterior.coords]
                draw.line(points, fill="#ffcf21", width=2)
        output.append(image)
    return output


def show_satellite_review(root, case, handle, key) -> None:
    st.subheader("双时相逐栋复核")
    pair = [case.imagery.get(f"satellite_{phase}") for phase in ("pre", "post")]
    if not all(pair):
        st.info("当前批次缺少已校验的双时相影像。")
        return
    footprints = next((layer for layer in handle.state.layers if layer.id.endswith(":building_footprints")), None)
    prediction = next((layer for layer in handle.state.layers if layer.color_property == "damage_class"), None)
    layer = footprints or prediction
    features = handle.state.features.get(layer.id, {}) if layer else {}
    if not features:
        st.info("请在任务 JSON 登记建筑轮廓，或导入同事件的逐建筑模型结果。")
        return
    with st.expander("打开双图并独立判读"):
        building = st.selectbox("复核建筑编号", sorted(features), index=None, key=f"{key}-review-object")
        if building is None:
            return
        detail = query_feature(case.run.event_id, layer.id, building)
        if not detail.geometry:
            st.info("所选对象缺少空间几何。")
            return
        # Browser inputs never supply chip paths or coordinates. Both views come from the
        # same validated stage-4 pixel grid and the selected registered building.
        paths = tuple(asset.path for asset in pair)
        try:
            images = _crops(*paths, detail.geometry, tuple(path.stat().st_mtime_ns for path in paths))
        except (ValueError, OSError) as exc:
            st.error(f"无法读取同视野影像。{type(exc).__name__}")
            return
        for col, image, label in zip(st.columns(2), images, ("灾前", "灾后")):
            col.image(image, caption=f"{label} · 相同像元窗口 · 黄色为对象轮廓", width="stretch")

        folder = case.path.parent
        from remote_image.modules.visualization.stage4 import local_path
        local_path(root, folder / "manual_reviews")
        history = review_history(folder)
        object_history = [row for row in history if row["building_id"] == building]
        with st.form(f"{key}-verdict-{building}", clear_on_submit=True):
            reviewer = st.text_input("核查人代号")
            verdict = st.selectbox("独立判读", [*LABELS.values(), "无法判断", "非建筑"], index=None)
            notes = st.text_input("判断依据")
            if st.form_submit_button("保存独立判读"):
                try:
                    save_verdict(folder, building, reviewer, verdict, notes)
                    st.rerun()
                except (ValueError, OSError) as exc:
                    st.error(str(exc))
        if object_history:
            st.dataframe([{"人工判读": row["decision"], "时间": row["time"]} for row in object_history],
                         hide_index=True)
            if prediction and building in handle.state.features.get(prediction.id, {}):
                with st.expander("查看模型预测"):
                    props = show_building_detail(case.run.event_id, prediction.id, building).properties
                    st.write(LABELS.get(props.get("damage_class")), props.get("confidence"))
        else:
            st.caption("保存判读后，可查看该对象已有的模型预测。")
        if history:
            import pandas as pd
            table = pd.DataFrame(history).assign(event_id=case.run.event_id, run_id=case.run.run_id)
            st.download_button("下载本批判读历史", csv_bytes(table),
                               f"{case.run.event_id}-{case.run.run_id}-review-history.csv", "text/csv")
