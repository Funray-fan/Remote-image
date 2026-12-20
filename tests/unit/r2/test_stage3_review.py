"""R2 第三阶段：模板不能充当结论，只有通过 QA 的人工记录才可交接。"""

import csv
from datetime import datetime, timedelta, timezone

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import LineString, box

from remote_image.core.contracts import RasterAsset, ReviewSpec
from remote_image.core.validation import validate_payload
from remote_image.modules.decision.interfaces import update_road_states
from remote_image.modules.flood.interfaces import (
    create_review_layer, ingest_review, join_uav_review, qa_review,
)


def _case(tmp_path):
    ortho_path = tmp_path / "ortho.tif"
    with rasterio.open(ortho_path, "w", driver="GTiff", width=20, height=20, count=1,
                       dtype="uint8", crs="EPSG:32650", transform=from_origin(0, 20, 1, 1)) as dst:
        dst.write(np.ones((1, 20, 20), dtype="uint8"))
    buildings = tmp_path / "buildings.gpkg"
    roads = tmp_path / "roads.gpkg"
    gpd.GeoDataFrame({"building_id": ["b1", "b2"], "study_area_id": ["area-1", "area-1"],
        "geometry": [box(1, 1, 3, 3), box(10, 10, 12, 12)]}, crs="EPSG:32650").to_file(buildings)
    gpd.GeoDataFrame({"edge_id": ["r1"],
        "geometry": [LineString([(1, 5), (15, 5)])]}, crs="EPSG:32650").to_file(roads)
    ortho = RasterAsset("ortho-1", ortho_path, None, "synthetic", "EPSG:32650",
                        source_type="uav_orthomosaic", is_substitute=True)
    return ortho, buildings, roads


def _edit(path, change):
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        fields, rows = reader.fieldnames, list(reader)
    change(rows)
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader(); writer.writerows(rows)


def test_pending_then_reviewed_road_handoff(tmp_path):
    ortho, buildings, roads = _case(tmp_path)
    (tmp_path / "road_evidence.png").write_bytes(b"synthetic evidence marker")
    path = tmp_path / "review_template.csv"
    template = create_review_layer(ortho, buildings, roads,
        ReviewSpec("e1", datetime.now(timezone.utc)), path)
    assert template.sample_n == 2 and template.road_sample_n == 1
    pending = ingest_review(path, "e1", "reviewer")
    assert pending.meta.study_area_id == "area-1"
    report = qa_review(pending, ortho, buildings, roads, 1)
    assert report.status == "warning" and report.metrics["pending"] == 3
    joined = join_uav_review(buildings, roads, pending, 1, tmp_path / "output")
    assert len(gpd.read_file(joined.artifacts["review_layer"])) == 3
    assert len(gpd.read_file(joined.artifacts["road_state_updates"])) == 0

    def mark(rows):
        road = next(row for row in rows if row["object_type"] == "road")
        road.update(review_status="reviewed", road_status="blocked", confirmation="confirmed",
                    evidence_uri="road_evidence.png", reviewed_at=datetime.now(timezone.utc).isoformat())
    _edit(path, mark)
    reviewed = ingest_review(path, "e1", "reviewer")
    joined = join_uav_review(buildings, roads, reviewed, 1, tmp_path / "output2")
    update = gpd.read_file(joined.artifacts["road_state_updates"])
    assert len(update) == 1 and update.iloc[0].road_status == "blocked"
    assert update.iloc[0].object_id == "r1"
    import json
    validate_payload("ReviewQAReport", json.loads(joined.artifacts["review_qa"].read_text(encoding="utf-8")))
    base_path = tmp_path / "base.gpkg"
    gpd.GeoDataFrame({"edge_id": ["r1"], "status": ["unknown"],
        "confirmation": ["unconfirmed"], "geometry": [LineString([(1, 5), (15, 5)])]},
        crs="EPSG:32650").to_file(base_path)
    handoff = update_road_states(base_path, joined, datetime.now(timezone.utc), tmp_path / "effective.gpkg")
    assert handoff.accepted_count == 1
    assert gpd.read_file(handoff.effective_states_path).iloc[0].status == "blocked"


def test_invalid_review_is_rejected(tmp_path):
    ortho, buildings, roads = _case(tmp_path)
    (tmp_path / "road_evidence.png").write_bytes(b"synthetic evidence marker")
    path = tmp_path / "review_template.csv"
    create_review_layer(ortho, buildings, roads, ReviewSpec("e1", datetime.now(timezone.utc)), path)

    def mark(rows):
        road = next(row for row in rows if row["object_type"] == "road")
        road.update(review_status="reviewed", road_status="blocked", confirmation="confirmed",
                    evidence_uri="road_evidence.png", reviewed_at=(datetime.now(timezone.utc)-timedelta(days=2)).isoformat(),
                    expires_at=(datetime.now(timezone.utc)-timedelta(days=1)).isoformat())
    _edit(path, mark)
    reviewed = ingest_review(path, "e1", "reviewer")
    report = qa_review(reviewed, ortho, buildings, roads, 1)
    assert report.status == "fail"
    with pytest.raises(ValueError, match="QA 未通过"):
        join_uav_review(buildings, roads, reviewed, 1, tmp_path / "output")


def test_template_has_no_conclusions_and_is_deterministic(tmp_path):
    ortho, buildings, roads = _case(tmp_path)
    a = create_review_layer(ortho, buildings, roads,
        ReviewSpec("e1", datetime.now(timezone.utc), sample_n=1, road_sample_n=0, seed=5), tmp_path / "a.csv")
    b = create_review_layer(ortho, buildings, roads,
        ReviewSpec("e1", datetime.now(timezone.utc), sample_n=1, road_sample_n=0, seed=5), tmp_path / "b.csv")
    assert a.sample_ids == b.sample_ids
    with a.template_path.open(newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.DictReader(handle))
    assert all(row["review_status"] == "pending" and not row["damage_class"] and not row["road_status"] for row in rows)


def test_zero_requested_samples_has_empty_outputs(tmp_path):
    ortho, buildings, roads = _case(tmp_path)
    path = tmp_path / "review_template.csv"
    template = create_review_layer(ortho, buildings, roads,
        ReviewSpec("e1", datetime.now(timezone.utc), sample_n=0, road_sample_n=0), path)
    assert template.sample_n == template.road_sample_n == 0
    review = ingest_review(path, "e1", "reviewer")
    joined = join_uav_review(buildings, roads, review, 1, tmp_path / "output")
    assert gpd.read_file(joined.artifacts["review_result"]).empty
    assert gpd.read_file(joined.artifacts["road_state_updates"]).empty


def test_missing_local_evidence_fails_qa(tmp_path):
    ortho, buildings, roads = _case(tmp_path)
    path = tmp_path / "review_template.csv"
    create_review_layer(ortho, buildings, roads, ReviewSpec("e1", datetime.now(timezone.utc)), path)
    def mark(rows):
        road = next(row for row in rows if row["object_type"] == "road")
        road.update(review_status="reviewed", road_status="blocked", confirmation="confirmed",
                    evidence_uri="missing.png", reviewed_at=datetime.now(timezone.utc).isoformat())
    _edit(path, mark)
    review = ingest_review(path, "e1", "reviewer")
    assert qa_review(review, ortho, buildings, roads, 1).status == "fail"
