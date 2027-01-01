import json
from pathlib import Path
import shutil

import pytest
from streamlit.testing.v1 import AppTest

from app.stage4 import _load_request
from remote_image.modules.visualization.interfaces import query_feature
from remote_image.modules.visualization.stage4 import load_stage4_case
from remote_image.workflows.stage4 import load_stage4_config, run_stage4
from scripts.prepare_c3_stage4_demo import prepare, run_demo

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    root = tmp_path_factory.mktemp("第四阶段")
    for directory in ("configs", "tests/fixtures/stage3_synthetic"):
        (root / directory).mkdir(parents=True)
    for file in ("tests/fixtures/stage3_synthetic/ortho_source.tif", "configs/c1-stage4-uav.example.json"):
        shutil.copyfile(ROOT / file, root / file)
    inputs = root / "work" / "demo"
    prepare(root, inputs)
    run_demo(root, inputs)
    return root, inputs


def summary(root, event, run):
    return root / "outputs" / event / "stage4" / run / "summary.json"


def test_template_review_routes_and_unreachable(demo):
    root, _ = demo
    preview = load_stage4_case(summary(root, "demo_uav", "template"), root)
    assert preview.run.status == "partial"
    assert "review_template" in preview.artifacts and preview.review is None
    assert preview.damage is None and not preview.decisions
    assert "data:image/png;base64," in preview.map(root, "input")[0].markup(public=True)

    case = load_stage4_case(summary(root, "demo_uav", "reviewed"), root)
    before, notes = case.map(root, "before")
    assert not notes
    after, notes = case.map(root, "after")
    assert not notes
    before_routes = next(rows for code, rows in before.state.features.items() if code.endswith(":routes"))
    after_routes = next(rows for code, rows in after.state.features.items() if code.endswith(":routes"))
    assert next(iter(before_routes.values()))["properties"]["length_m"] == 28
    assert next(iter(after_routes.values()))["properties"]["length_m"] == 48
    review = next(code for code in after.state.features if code.endswith(":review"))
    item = query_feature(case.run.event_id, review, "building:B-02")
    assert item.properties["display_confirmation"] == "confirmed"
    assert "reviewer_id" not in after.markup(public=True)
    with pytest.raises(ValueError):
        query_feature("demo_sat", review, "building:B-02")

    failed_route = load_stage4_case(summary(root, "demo_uav", "unreachable"), root)
    handle, notes = failed_route.map(root, "after")
    assert not notes
    assert handle.state.route_summary["unreachable_pairs"] == [["BASE", "TARGET"]]
    assert not next(rows for code, rows in handle.state.features.items() if code.endswith(":routes"))


def test_history_event_switch_and_fresh_session(demo):
    root, _ = demo

    def page(base):
        from pathlib import Path
        from app.stage4 import show_stage4

        show_stage4(Path(base))

    def history():
        app = AppTest.from_function(page, default_timeout=30, args=(str(root),)).run()
        app.radio[0].set_value("查看历史批次").run()
        return app

    app = history()
    app.selectbox[0].set_value("demo_uav").run()
    assert not app.exception and not app.error
    assert app.header[0].value.startswith("demo_uav / ")
    app.selectbox[0].set_value("demo_sat").run()
    assert not app.exception and not app.error
    assert app.header[0].value == "demo_sat / preview"
    assert all("正射" not in item.value for item in app.text)
    assert all("demo_uav" not in item.label for item in app.get("download_button"))
    fresh = history()
    fresh.selectbox[0].set_value("demo_sat").run()
    assert fresh.header[0].value == "demo_sat / preview"


def test_reject_wrong_mode_source_and_summary(demo):
    root, inputs = demo
    with pytest.raises(ValueError, match="入口"):
        _load_request(root, inputs / "template.json", "卫星双时相")
    request = json.loads((inputs / "satellite.json").read_text(encoding="utf-8"))
    catalog = json.loads((root / request["assets_path"]).read_text(encoding="utf-8"))
    catalog["assets"][1]["asset"]["source_type"] = "uav_orthomosaic"
    bad_assets = inputs / "wrong_assets.json"
    bad_assets.write_text(json.dumps(catalog), encoding="utf-8")
    bad_request = inputs / "wrong_request.json"
    bad_request.write_text(json.dumps({**request, "assets_path": bad_assets.relative_to(root).as_posix()}),
                           encoding="utf-8")
    with pytest.raises(ValueError, match="satellite 来源"):
        _load_request(root, bad_request, "卫星双时相")

    original = summary(root, "demo_sat", "preview")
    mismatched = summary(root, "demo_uav", "spoofed")
    mismatched.parent.mkdir()
    mismatched.write_bytes(original.read_bytes())
    with pytest.raises(ValueError, match="与目录不一致"):
        load_stage4_case(mismatched, root)


def test_raw_failure_keeps_real_progress(demo, monkeypatch):
    root, inputs = demo
    monkeypatch.delenv("REMOTE_IMAGE_ODM_COMMAND", raising=False)
    config = load_stage4_config(inputs / "raw.json", root)
    captured = []
    run = run_stage4(config, on_step=lambda name, status: captured.append((name, status)))
    assert run.status == "failed"
    assert captured == [
        ("read_flight_metadata", "running"), ("read_flight_metadata", "pass"),
        ("build_orthomosaic", "running"), ("build_orthomosaic", "fail"),
    ]
    failed = load_stage4_case(summary(root, "demo_uav", "raw-engine-check"), root)
    assert failed.run.status == "failed"
    assert not failed.imagery
    assert not failed.decisions
