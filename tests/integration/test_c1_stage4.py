from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from remote_image.core.contracts import (
    ApplicabilityReport,
    AssetRecord,
    CheckItem,
    DecisionComparison,
    DecisionSnapshot,
    NetworkSpec,
    OrthomosaicQualityReport,
    PriorityResult,
    QualityReport,
    RasterAsset,
    ResultMeta,
    ReviewQAReport,
    ReviewResult,
    ReviewTemplate,
    RoadGraph,
    RoadStateUpdateResult,
    RouteResult,
)
from remote_image.core.serialization import to_payload
from remote_image.core.validation import validate_payload
from remote_image.workflows.stage4 import (
    Stage4Config,
    assemble_decision,
    load_stage4_config,
    run_stage4,
)


EVENT = "stage4-event"
AREA = "stage4-area"
RUN = "run-001"
AS_OF = "2030-01-02T00:00:00+00:00"


class Stage4ConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_rejects_path_traversal_and_conflicting_ortho_sources(self):
        config_path, payload = _write_config(self.root, include_orthorequest=True)
        payload["area_path"] = "../outside.geojson"
        config_path.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "area_path"):
            load_stage4_config(config_path, self.root)

        payload["area_path"] = "data/area.geojson"
        config_path.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "二选一"):
            load_stage4_config(config_path, self.root)

    def test_cross_sensor_mode_validation_accepts_disabled_auto_inference(self):
        config_path, _ = _write_config(self.root, mode="cross_sensor_eval", allow_cross=False)
        config = load_stage4_config(config_path, self.root)
        self.assertEqual(config.mode, "cross_sensor_eval")
        self.assertFalse(config.allow_cross_sensor_inference)

    def test_repository_example_configs_load_for_both_uav_entrypoints(self):
        project = Path(__file__).resolve().parents[2]
        existing = load_stage4_config(project / "configs" / "c1-stage4-uav.example.json", project)
        raw = load_stage4_config(project / "configs" / "c1-stage4-raw.example.json", project)
        self.assertIsNotNone(existing.ortho_asset_path)
        self.assertIsNone(existing.orthomosaic_request)
        self.assertIsNone(raw.ortho_asset_path)
        self.assertIsNotNone(raw.orthomosaic_request)


class C1Stage4RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_uav_template_runs_without_satellite_model_or_damage_result(self):
        config_path, payload = _write_config(self.root)
        config = load_stage4_config(config_path, self.root)
        backend = _template_backend(self.root, payload)
        with patch("remote_image.workflows.stage4._default_backend", return_value=backend):
            result = run_stage4(config)
        self.assertEqual(result.status, "partial")
        self.assertEqual(result.stage, "stage3")
        self.assertIn("orthophoto", result.artifacts)
        self.assertIn("review_template", result.artifacts)
        self.assertNotIn("damage_result", result.artifacts)
        self.assertNotIn("decision_comparison", result.artifacts)
        summary_path = self.root / "outputs" / EVENT / "stage4" / RUN / "summary.json"
        validate_payload("PipelineRunResult", json.loads(summary_path.read_text(encoding="utf-8")))
        manifest = json.loads((summary_path.parent / "run_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["mode"], "uav_review")
        self.assertTrue(any("仅生成待核查模板" in item for item in manifest["warnings"]))
        with patch("remote_image.workflows.stage4._default_backend", return_value=backend):
            with self.assertRaisesRegex(ValueError, "禁止覆盖"):
                run_stage4(config)

    def test_ortho_checkpoints_are_forwarded_and_hashed(self):
        path, payload = _write_config(self.root)
        points = self.root / "checkpoints.csv"
        points.write_text("reference_x,reference_y,measured_x,measured_y\n0,0,1,0\n", encoding="utf8")
        payload["check_points_path"] = points.name
        path.write_text(json.dumps(payload), encoding="utf8")
        config = load_stage4_config(path, self.root)
        backend = _template_backend(self.root, payload)
        with patch.object(backend, "check_ortho", wraps=backend.check_ortho) as check, patch(
            "remote_image.workflows.stage4._default_backend", return_value=backend
        ):
            run_stage4(config)
        self.assertEqual(check.call_args.args[1], points.resolve())
        run = self.root / "outputs" / EVENT / "stage4" / RUN / "run_manifest.json"
        hashes = json.loads(run.read_text(encoding="utf8"))["input_sha256"]
        self.assertEqual(hashes["check_points"], hashlib.sha256(points.read_bytes()).hexdigest())
        payload["check_points_path"] = "../outside.csv"
        path.write_text(json.dumps(payload), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "check_points_path"):
            load_stage4_config(path, self.root)

    def test_cross_sensor_without_authorization_never_calls_predictor(self):
        config_path, payload = _write_config(self.root, mode="cross_sensor_eval", allow_cross=False)
        config = load_stage4_config(config_path, self.root)
        backend = _template_backend(self.root, payload)
        called = {"predict": 0}

        def forbidden(*args, **kwargs):
            called["predict"] += 1
            raise AssertionError("predictor must not be called")

        backend.predict_uav = forbidden
        with patch("remote_image.workflows.stage4._default_backend", return_value=backend):
            result = run_stage4(config)
        self.assertNotEqual(result.status, "failed")
        self.assertEqual(called["predict"], 0)
        self.assertTrue(any("未获显式授权" in item for item in result.warnings))

    def test_cross_sensor_not_applicable_model_never_calls_predictor(self):
        config_path, payload = _write_config(
            self.root, mode="cross_sensor_eval", allow_cross=True, with_model=True
        )
        config = load_stage4_config(config_path, self.root)
        backend = _template_backend(self.root, payload)
        called = {"predict": 0}

        def applicability(manifest, asset):
            return ApplicabilityReport(
                status="pass", applicability="not_applicable",
                model_name=manifest.model_name, model_version=manifest.model_version,
                asset_id=asset.asset_id,
            )

        def forbidden(*args, **kwargs):
            called["predict"] += 1
            raise AssertionError("predictor must not be called for not_applicable input")

        backend.check_applicability = applicability
        backend.predict_uav = forbidden
        with patch("remote_image.workflows.stage4._default_backend", return_value=backend):
            result = run_stage4(config)
        self.assertNotEqual(result.status, "failed")
        self.assertEqual(called["predict"], 0)
        self.assertTrue(any("不可应用" in item for item in result.warnings))

    def test_satellite_pair_is_recorded_as_stage2(self):
        config_path, payload = _write_config(self.root, mode="satellite_pair")
        config = load_stage4_config(config_path, self.root)
        backend = _template_backend(self.root, payload)
        backend.validate_raster_pair = lambda pre, post: None
        with patch("remote_image.workflows.stage4._default_backend", return_value=backend):
            result = run_stage4(config)
        self.assertEqual(result.stage, "stage2")
        self.assertNotEqual(result.status, "failed")

    def test_uav_review_generates_before_after_comparison_without_satellite(self):
        config_path, payload = _write_config(self.root, with_review=True, with_decisions=True)
        config = load_stage4_config(config_path, self.root)
        backend = _decision_backend(self.root, payload, config)
        with patch("remote_image.workflows.stage4._default_backend", return_value=backend):
            result = run_stage4(config)
        self.assertEqual(result.status, "partial")
        self.assertIn("review_result", result.artifacts)
        self.assertIn("before_decision", result.artifacts)
        self.assertIn("after_decision", result.artifacts)
        self.assertIn("decision_comparison", result.artifacts)
        self.assertIn("layer_manifest", result.artifacts)
        comparison = json.loads(
            (self.root / "outputs" / EVENT / "stage4" / RUN / "decision_comparison.json").read_text(encoding="utf-8")
        )
        validate_payload("DecisionComparison", comparison)
        self.assertTrue(comparison["inputs_and_parameters_match"])
        run_dir = self.root / "outputs" / EVENT / "stage4" / RUN
        for path in run_dir.rglob("*.json"):
            self.assertNotIn(str(self.root.resolve()), path.read_text(encoding="utf-8"), str(path))

    def test_raw_photo_mode_builds_registers_and_records_flight_provenance(self):
        config_path, payload = _write_config(
            self.root, include_orthorequest=True, existing_ortho=False
        )
        config = load_stage4_config(config_path, self.root)
        backend = _template_backend(self.root, payload)
        calls = {}

        def build(request):
            path = self.root / "data" / "built_ortho.tif"
            path.write_bytes(b"synthetic built orthophoto")
            return RasterAsset(
                "built-ortho", path, None, "OpenDroneMap export", "EPSG:32650",
                0.1, ("R", "G", "B"), source_type="uav_orthomosaic",
            )

        def register(**kwargs):
            calls.update(kwargs)
            folder = Path(kwargs["output_dir"])
            folder.mkdir(parents=True, exist_ok=True)
            output = folder / "ortho.tif"
            output.write_bytes(b"synthetic registered orthophoto")
            asset_json = folder / "ortho_asset.json"
            asset_json.write_text(json.dumps({"fixture_only": True}), encoding="utf-8")
            catalog = folder / "assets.json"
            catalog.write_text(json.dumps({"schema_version": "2.0", "event_id": None, "assets": []}),
                               encoding="utf-8")
            report = folder / "ortho_clip_report.json"
            report.write_text(json.dumps(to_payload(OrthomosaicQualityReport(status="pass"))),
                              encoding="utf-8")
            asset = RasterAsset(
                "built-ortho-clip", output, kwargs["acquired_at"], kwargs["source"],
                "EPSG:32650", 0.1, ("R", "G", "B"), source_type="uav_orthomosaic",
            )
            return SimpleNamespace(
                ortho_asset=asset, catalog_path=catalog,
                artifacts={"ortho_asset": asset_json, "ortho_clip_report": report, "assets": catalog},
            )

        backend.build_orthomosaic = build
        backend.register_ortho = register

        def create_template(asset, buildings, roads, spec, output):
            output.write_text("event_id,reviewer_id\n", encoding="utf-8")
            output.with_suffix(".manifest.json").write_text(
                json.dumps({"event_id": EVENT, "orthophoto": to_payload(asset)}), encoding="utf-8"
            )
            return ReviewTemplate(EVENT, output, ("b1",), 1, 42, 1, "stratified_area")

        backend.create_review_layer = create_template
        with patch("remote_image.workflows.stage4._default_backend", return_value=backend):
            result = run_stage4(config)
        self.assertEqual(result.status, "partial")
        self.assertEqual(calls["event_id"], EVENT)
        self.assertEqual(calls["source"], "synthetic")
        self.assertEqual(calls["license_id"], "synthetic-fixture")
        self.assertEqual(calls["acquired_at"], datetime(2026, 11, 20, tzinfo=timezone.utc))
        catalog = json.loads(
            Path(calls["output_dir"]).with_name("registered").joinpath("assets.json").read_text(encoding="utf-8")
        )
        self.assertEqual(catalog["event_id"], EVENT)
        self.assertIn("ortho.assets", result.artifacts)


class AssembleDecisionTests(unittest.TestCase):
    def test_assembles_comparable_decision_with_base_inputs(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            routes = root / "routes.gpkg"
            priority = root / "priority.gpkg"
            roads = root / "roads.gpkg"
            points = root / "points.gpkg"
            for path in (routes, priority, roads, points):
                path.write_bytes(b"synthetic")
            meta = ResultMeta("2.0", EVENT, AREA, ("asset",), "test", "1")
            result = assemble_decision(
                RouteResult(meta, routes, 1, (), 0, "distance"),
                PriorityResult(meta, priority, {}, ("damage", "population", "access"), 1),
                roads,
                points,
                root / "before",
            )
            self.assertTrue({"routes", "priority_areas", "road_network", "rescue_points"} <= set(result.artifacts))
            self.assertEqual(result.meta.event_id, EVENT)
            self.assertEqual(result.meta.study_area_id, AREA)


def _base_payload() -> dict:
    return {
        "config_version": "stage4-proposal-1.1",
        "mode": "uav_review",
        "event_id": EVENT,
        "study_area_id": AREA,
        "run_id": RUN,
        "area_path": "data/area.geojson",
        "target_crs": "EPSG:32650",
        "assets_path": "data/assets.json",
        "pre_event_id": None,
        "post_satellite_id": None,
        "damage_result_path": None,
        "ortho_asset_path": "data/ortho_asset.json",
        "orthomosaic_request": None,
        "buildings_path": "data/buildings.gpkg",
        "roads_path": None,
        "rescue_points_path": None,
        "population_path": None,
        "review_path": None,
        "as_of": AS_OF,
        "model_manifest_path": None,
        "allow_cross_sensor_inference": False,
        "unknown_policy": "exclude",
    }


def _write_config(root: Path, *, mode: str = "uav_review", allow_cross: bool = False,
                  include_orthorequest: bool = False, with_review: bool = False,
                  with_decisions: bool = False, existing_ortho: bool = True,
                  with_model: bool = False):
    data = root / "data"
    data.mkdir(parents=True)
    raster = data / "ortho.tif"
    raster.write_bytes(b"synthetic raster placeholder")
    (data / "area.geojson").write_text('{"type":"FeatureCollection","features":[]}', encoding="utf-8")
    (data / "buildings.gpkg").write_bytes(b"synthetic buildings")
    if with_decisions:
        (data / "roads.gpkg").write_bytes(b"synthetic roads")
        (data / "points.gpkg").write_bytes(b"synthetic points")
    digest = hashlib.sha256(raster.read_bytes()).hexdigest()
    acquired = datetime(2026, 11, 20, tzinfo=timezone.utc)
    ortho = RasterAsset("ortho-asset", Path("data/ortho.tif"), acquired, "synthetic", "EPSG:32650",
                        0.1, ("R", "G", "B"), source_type="uav_orthomosaic", is_substitute=True)
    pre = RasterAsset("pre-post", Path("data/ortho.tif"), acquired, "synthetic pre", "EPSG:32650",
                      0.1, ("R", "G", "B"), source_type="satellite", is_substitute=True)
    post = RasterAsset("pre-post", Path("data/ortho.tif"), acquired, "synthetic post", "EPSG:32650",
                       0.1, ("R", "G", "B"), source_type="satellite", is_substitute=True)
    post = RasterAsset("post-sat", post.path, datetime(2026, 11, 21, tzinfo=timezone.utc), post.source,
                       post.coordinate_reference_system, post.pixel_size_m, post.bands,
                       source_type="satellite", is_substitute=True)

    def entry(asset):
        record = AssetRecord(asset.asset_id, None, None, "synthetic-fixture", digest,
                             str(asset.path), (asset.acquired_at, asset.acquired_at), "usable")
        return {"asset": to_payload(asset), "record": to_payload(record)}

    catalog = {"schema_version": "2.0", "event_id": EVENT, "updated_at": AS_OF,
               "assets": [entry(ortho), entry(pre), entry(post)]}
    (data / "assets.json").write_text(json.dumps(catalog), encoding="utf-8")
    (data / "ortho_asset.json").write_text(json.dumps(to_payload(ortho)), encoding="utf-8")

    payload = _base_payload()
    payload["mode"] = mode
    payload["allow_cross_sensor_inference"] = allow_cross
    if mode == "satellite_pair":
        payload["pre_event_id"] = "pre-post"
        payload["post_satellite_id"] = "post-sat"
        payload["ortho_asset_path"] = None
    elif mode == "cross_sensor_eval":
        payload["pre_event_id"] = "pre-post"
    if with_decisions:
        payload["roads_path"] = "data/roads.gpkg"
        payload["rescue_points_path"] = "data/points.gpkg"
    if with_review:
        review = data / "review.csv"
        review.write_text(
            "event_id,object_type,object_id,reviewer_id\n"
            f"{EVENT},road,r1,reviewer-a\n",
            encoding="utf-8",
        )
        (data / "review.manifest.json").write_text(json.dumps({
            "event_id": EVENT,
            "orthophoto": to_payload(ortho),
        }), encoding="utf-8")
        payload["review_path"] = "data/review.csv"
    if with_model:
        model = root / "model"
        model.mkdir()
        weight = model / "weight.placeholder"
        weight.write_bytes(b"synthetic model weight placeholder")
        evaluation = {
            "schema_version": "2.0", "status": "warning", "checks": [], "metrics": {},
            "warnings": ["synthetic evaluation fixture"], "artifacts": {},
            "model_name": "fixture_damage_model", "model_version": "2.0.0",
            "dataset_name": "synthetic-cross-sensor", "dataset_version": "1",
            "split": "test", "sample_count": 1,
            "class_counts": {"no-damage": 1}, "seed": 1,
            "split_strategy": "scene_or_image_pair", "spatial_overlap_checked": True,
            "per_class": {"no-damage": {"f1": None}}, "confusion_matrix": [[1]],
            "limitations": ["synthetic fixture only"],
        }
        evaluation_path = model / "evaluation.json"
        evaluation_path.write_text(json.dumps(evaluation), encoding="utf-8")
        manifest = {
            "schema_version": "2.0", "model_name": "fixture_damage_model",
            "model_version": "2.0.0", "task": "building_damage",
            "weights_path": "model/weight.placeholder",
            "weights_sha256": hashlib.sha256(weight.read_bytes()).hexdigest(),
            "input_spec": {
                "sensors": ["satellite"], "bands": ["R", "G", "B"],
                "pixel_size_min_m": 0.1, "pixel_size_max_m": 2.0,
                "requires_pre_event": False, "normalization": {},
                "tile_size_px": 256, "nodata_policy": "mask_and_ignore",
            },
            "inference_defaults": {
                "tile_size_px": 256, "overlap_ratio": 0.2,
                "confidence_threshold": 0.5, "device": "cpu", "batch_size": 1,
            },
            "inference_limits": {
                "tile_size_min_px": 128, "tile_size_max_px": 512,
                "allowed_tile_sizes_px": [128, 256, 512], "overlap_ratio_max": 0.75,
                "confidence_threshold_min": 0.0, "confidence_threshold_max": 1.0,
                "allowed_devices": ["cpu"], "batch_size_max": 4,
            },
            "object_aggregation": {
                "geometry_source": "model_localization", "id_rule": "model_stable_id",
                "background_code": 255, "damage_class_map": {"0": "no-damage"},
                "confidence_definition": "mean_class_probability",
                "low_confidence_policy": "un-classified",
                "tile_merge_rule": "mean_probability_over_valid_overlap",
                "empty_pixel_policy": "un-classified_null_confidence_with_reason",
            },
            "class_map": {"0": "no-damage"}, "dependencies": {"python": ">=3.10"},
            "evaluation_path": "model/evaluation.json",
        }
        manifest_path = model / "model_manifest.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        payload["model_manifest_path"] = "model/model_manifest.json"
    if include_orthorequest:
        photos = data / "photos"
        photos.mkdir(exist_ok=True)
        (photos / "flight.csv").write_text(
            "event_id,study_area_id,included,captured_at,source,license_id\n"
            f"{EVENT},{AREA},true,2026-11-20T00:00:00+00:00,synthetic,synthetic-fixture\n",
            encoding="utf-8",
        )
        payload["orthomosaic_request"] = {
            "event_id": EVENT,
            "study_area": {
                "identifier": AREA,
                "boundary": "data/area.geojson",
                "coordinate_reference_system": "EPSG:32650",
            },
            "image_directory": "data/photos",
            "positioning_source": "GNSS",
            "control_source": "none",
            "ground_control_points": None,
            "output_dir": f"outputs/{EVENT}/stage4/{RUN}/odm",
        }
        if not existing_ortho:
            payload["ortho_asset_path"] = None
    path = root / "stage4.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path, payload


def _template_backend(root: Path, payload: dict):
    asset = _asset_from_payload(root, payload)

    def check(asset, points, crs, minimum):
        return OrthomosaicQualityReport(
            status="warning", checks=(CheckItem("valid", "warning", ">=0.8", "0.9", "synthetic"),),
            metrics={"fixture_only": True}, warnings=("没有独立检查点。",),
            artifacts={"orthophoto": asset.path},
        )

    def coverage(asset, area, crs, minimum):
        return QualityReport(status="pass", metrics={"study_area_coverage": 1.0})

    def create_template(asset, buildings, roads, spec, output):
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text("event_id,reviewer_id\n", encoding="utf-8")
        output.with_suffix(".manifest.json").write_text(json.dumps({
            "event_id": EVENT, "orthophoto": to_payload(asset),
        }), encoding="utf-8")
        return ReviewTemplate(EVENT, output, ("b1",), 1, 42, 1, "stratified_area")

    def forbidden(*args, **kwargs):
        raise AssertionError("unexpected backend call")

    return SimpleNamespace(
        build_orthomosaic=forbidden, register_ortho=forbidden, check_ortho=check,
        measure_aoi_coverage=coverage, create_review_layer=create_template,
        ingest_review=forbidden, qa_review=forbidden, join_uav_review=forbidden,
        build_road_graph=forbidden, update_road_states=forbidden, plan_routes=forbidden,
        rank_priority_areas=forbidden, compare_decisions=None, rescue_ids=forbidden,
        check_applicability=forbidden, predict_damage=forbidden, predict_uav=forbidden,
        validate_raster_pair=forbidden,
    )


def _decision_backend(root: Path, payload: dict, config: Stage4Config):
    asset = _asset_from_payload(root, payload)
    run_dir = root / "outputs" / EVENT / "stage4" / RUN

    def check(asset, points, crs, minimum):
        return OrthomosaicQualityReport(status="warning", warnings=("没有独立检查点。",),
                                        artifacts={"orthophoto": asset.path})

    def coverage(asset, area, crs, minimum):
        return QualityReport(status="pass", metrics={"study_area_coverage": 1.0})

    def graph(roads, spec):
        path = root / "graph" / "edges.gpkg"
        nodes = path.with_name("nodes.gpkg")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"synthetic edges")
        nodes.write_bytes(b"synthetic nodes")
        path.with_name("network_report.json").write_text(
            json.dumps(to_payload(QualityReport(status="warning", warnings=("synthetic",)))),
            encoding="utf-8",
        )
        return RoadGraph(nodes, path, "EPSG:32650", True, 2, 1, spec)

    def ingest(path, event_id, reviewer):
        meta = ResultMeta("2.0", event_id, AREA, ("ortho-asset",), "manual_uav_review", "1.0",
                          {"reviewer_id": reviewer, "template_manifest": "data/review.manifest.json"})
        return ReviewResult({"review_table": Path(path)}, meta)

    def qa(review, asset, buildings, roads, tolerance):
        path = Path(review.artifacts["review_table"]).with_name("review_qa.json")
        report = ReviewQAReport(status="pass", warnings=("synthetic review",))
        path.write_text(json.dumps(to_payload(report)), encoding="utf-8")
        return report

    def join(buildings, roads, review, tolerance, output):
        output.mkdir(parents=True, exist_ok=True)
        review_result = output / "review_result.gpkg"
        updates = output / "road_state_updates.gpkg"
        review_result.write_bytes(b"synthetic review result")
        updates.write_bytes(b"synthetic road updates")
        qa_path = Path(review.artifacts["review_table"]).with_name("review_qa.json")
        return ReviewResult(
            {"review_table": review.artifacts["review_table"], "review_result": review_result,
             "road_state_updates": updates, "review_qa": qa_path},
            ResultMeta("2.0", EVENT, AREA, ("ortho-asset",), "manual_uav_review", "1.0"),
        )

    def update(base, review, as_of, output):
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"effective states")
        changes = output.with_suffix(".changes.csv")
        changes.write_text("edge_id,accepted\nr1,true\n", encoding="utf-8")
        report = QualityReport(status="pass", metrics={"accepted": 1, "rejected": 0})
        return RoadStateUpdateResult(output, changes, 1, 0, as_of, report)

    def routes(request):
        phase = "before" if not request.review_result else "after"
        path = run_dir / phase / "routes.gpkg"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"synthetic routes")
        meta = ResultMeta("2.0", EVENT, AREA, (), "test_routes", "1.0")
        return RouteResult(meta, path, 1, (), 0, "distance")

    def priority(request, route):
        path = route.routes_path.with_name("priority_areas.gpkg")
        path.write_bytes(b"synthetic priority")
        meta = ResultMeta("2.0", EVENT, AREA, (), "test_priority", "1.0")
        return PriorityResult(meta, path, {}, ("damage", "population", "access"), 1)

    def compare(before, after, before_options, after_options):
        before_path = run_dir / "before" / "decision_result.json"
        after_path = run_dir / "after" / "decision_result.json"
        before_snapshot = DecisionSnapshot("before", before_path, 0, 1, 100.0, 1.0, 0.0, {})
        after_snapshot = DecisionSnapshot("after", after_path, 0, 1, 120.0, 1.2, 0.0, {})
        return DecisionComparison(EVENT, before_snapshot, after_snapshot, True,
                                  (("base", "target"),), (), (), ("synthetic comparison",))

    def forbidden(*args, **kwargs):
        raise AssertionError("unexpected call")

    return SimpleNamespace(
        build_orthomosaic=forbidden, register_ortho=forbidden, check_ortho=check,
        measure_aoi_coverage=coverage, create_review_layer=forbidden, ingest_review=ingest,
        qa_review=qa, join_uav_review=join, build_road_graph=graph,
        update_road_states=update, plan_routes=routes, rank_priority_areas=priority,
        compare_decisions=compare, rescue_ids=lambda path, crs: (("base",), ("target",)),
        check_applicability=forbidden, predict_damage=forbidden, predict_uav=forbidden,
        validate_raster_pair=forbidden,
    )


def _asset_from_payload(root: Path, payload: dict) -> RasterAsset:
    if payload.get("ortho_asset_path") is None:
        return RasterAsset(
            "placeholder-ortho", root / "data" / "ortho.tif", None, "synthetic",
            "EPSG:32650", 0.1, ("R", "G", "B"), source_type="uav_orthomosaic",
        )
    data = json.loads((root / payload["ortho_asset_path"]).read_text(encoding="utf-8"))
    from remote_image.core.serialization import from_payload

    asset = from_payload(RasterAsset, data)
    return RasterAsset(**{**asset.__dict__, "path": root / asset.path})


if __name__ == "__main__":
    unittest.main()
