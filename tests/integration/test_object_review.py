import json
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest
from app.object_review import csv_bytes, history, queue, records, save_verdict

def test_review_separate_from_prediction(tmp_path):
    df = pd.DataFrame(dict(building_id=["a","b","c"], confidence=[.1,.3,.5],
                           damage_class=["no-damage","destroyed","un-classified"]))
    assert queue(df,{}).building_id.tolist()==["b","c","a"]
    with pytest.raises(ValueError):
        save_verdict(tmp_path,"b","","无法判断","")
    for verdict in ("非建筑","无法判断"):
        save_verdict(tmp_path,"b","test",verdict,"=1+1")
    table = queue(df,records(tmp_path))
    assert table.iloc[0].decision=="无法判断"
    assert table.iloc[0].damage_class=="destroyed"
    assert "'=1+1" in csv_bytes(table).decode("utf-8-sig")
    assert len(list((tmp_path/"manual_reviews").glob("*.json")))==2


def test_review_local_only(tmp_path):
    base = tmp_path/"outputs/local/run"
    out = base/"event/stage2"
    out.mkdir(parents=True)
    (out/"damage_result.json").write_text(json.dumps({"meta":{"parameters":{"sample":False,"pixel_only":False}}}))
    (out/"damage_vector.gpkg").touch()
    (tmp_path/"outside").touch()
    (base/"inputs.json").write_text(json.dumps({"pre":"outside","post":"outside"}))
    assert not history(tmp_path)
    (base/"inputs.json").write_text(json.dumps({"pre":"outputs/local/run/pre.tif","post":"outputs/local/run/post.tif"}))
    for k in ("pre","post"):
        (base/f"{k}.tif").touch()
    assert out in history(tmp_path)
