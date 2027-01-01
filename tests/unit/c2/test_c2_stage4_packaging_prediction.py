from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


PACKAGE_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PACKAGE_ROOT / "src"))

from remote_image.core.contracts import (  # noqa: E402
    DamageRequest,
    DamageResult,
    InferenceLimits,
    InferenceOptions,
    ModelArtifact,
    ModelInputSpec,
    ModelManifest,
    ObjectAggregationSpec,
    RasterAsset,
    ResultMeta,
    StudyArea,
    TrainingConfig,
)
from remote_image.core.model_manifest import load_model_manifest  # noqa: E402
from remote_image.core.validation import validate_contract  # noqa: E402
from remote_image.modules.damage.interfaces import predict  # noqa: E402
from remote_image.modules.damage.prediction import PredictionError  # noqa: E402
from remote_image.modules.damage.stage4 import (  # noqa: E402
    _EvaluationIdentity,
    evaluate_footprint_predictions,
)
from remote_image.modules.damage.stage4_packaging import (  # noqa: E402
    Stage4PackageError,
    package_model_stage4,
)


CLASS_MAP = {
    "0": "no-damage",
    "1": "minor-damage",
    "2": "major-damage",
    "3": "destroyed",
    "4": "un-classified",
}


def _spec() -> ModelInputSpec:
    return ModelInputSpec(
        sensors=("satellite",),
        bands=("R", "G", "B"),
        pixel_size_min_m=0.1,
        pixel_size_max_m=1.0,
        requires_pre_event=True,
        normalization={
            "input_scale": 1 / 255.0,
            "mean_r": 0.485,
            "mean_g": 0.456,
            "mean_b": 0.406,
            "std_r": 0.229,
            "std_g": 0.224,
            "std_b": 0.225,
        },
        tile_size_px=128,
        nodata_policy="mask_invalid_pixels",
    )


def _aggregation() -> ObjectAggregationSpec:
    return ObjectAggregationSpec(
        geometry_source="model_localization",
        id_rule="stable building_id",
        background_code=255,
        damage_class_map=dict(CLASS_MAP),
        confidence_definition="mean_class_probability",
        low_confidence_policy="un-classified",
    )


def _manifest() -> ModelManifest:
    return ModelManifest(
        model_name="baseline",
        model_version="v1",
        task="building_damage",
        weights_path=Path("model.pt"),
        weights_sha256="0" * 64,
        input_spec=_spec(),
        inference_defaults=InferenceOptions(
            tile_size_px=128,
            overlap_ratio=0.25,
            confidence_threshold=0.3,
            device="cpu",
            batch_size=1,
        ),
        inference_limits=InferenceLimits(
            tile_size_min_px=1,
            tile_size_max_px=1024,
            allowed_tile_sizes_px=(128,),
            overlap_ratio_max=0.75,
            confidence_threshold_min=0.0,
            confidence_threshold_max=1.0,
            allowed_devices=("cpu", "cuda"),
            batch_size_max=8,
        ),
        object_aggregation=_aggregation(),
        class_map=dict(CLASS_MAP),
        dependencies={"python": "3.11"},
        evaluation_path=Path("evaluation.json"),
    )


def _request(root: Path, *, footprint: bool = True) -> DamageRequest:
    pre = root / "pre.tif"
    post = root / "post.tif"
    pre.write_bytes(b"pre")
    post.write_bytes(b"post")
    footprints = None
    if footprint:
        footprints = root / "buildings.gpkg"
        footprints.write_bytes(b"buildings")
    return DamageRequest(
        event_id="event-a",
        study_area=StudyArea("area", "area.geojson", "EPSG:32650"),
        pre_event=RasterAsset(
            "pre",
            pre,
            datetime(2026, 1, 1, tzinfo=timezone.utc),
            "satellite",
            "EPSG:32650",
            pixel_size_m=0.5,
            bands=("R", "G", "B"),
            source_type="satellite",
        ),
        post_event=RasterAsset(
            "post",
            post,
            datetime(2026, 1, 2, tzinfo=timezone.utc),
            "satellite",
            "EPSG:32650",
            pixel_size_m=0.5,
            bands=("R", "G", "B"),
            source_type="satellite",
        ),
        building_footprints=footprints,
        model_name="baseline",
        model_version="v1",
    )


class _FakeAdapter:
    name = "baseline"
    version = "v1"

    def __init__(self) -> None:
        self.calls: list[tuple[DamageRequest, InferenceOptions]] = []

    def predict(self, request, options):
        self.calls.append((request, options))
        return DamageResult(
            artifacts={},
            model_name=self.name,
            model_version=self.version,
            meta=ResultMeta(
                schema_version="2.0",
                event_id=request.event_id,
                study_area_id=request.study_area.identifier,
                input_asset_ids=tuple(
                    item.asset_id
                    for item in (request.pre_event, request.post_event)
                    if item is not None
                ),
                method="building_damage",
                method_version=self.version,
            ),
        )


class C2Stage4PackagingTests(unittest.TestCase):
    def test_package_model_is_immutable_and_passes_v2_loader(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "pyproject.toml").write_text("[project]\nname='fixture'\n", encoding="utf-8")
            weights = root / "source.pt"
            weights.write_bytes(b"weights")
            sha = hashlib.sha256(weights.read_bytes()).hexdigest()
            fixed = root / "fixed_sample.json"
            fixed.write_text('{"sample": true}\n', encoding="utf-8")
            report = evaluate_footprint_predictions(
                {
                    "a": "no-damage",
                    "b": "minor-damage",
                    "c": "major-damage",
                    "d": "destroyed",
                },
                {
                    "a": "no-damage",
                    "b": "minor-damage",
                    "c": "major-damage",
                    "d": "destroyed",
                },
                identity=_EvaluationIdentity(
                    model_name="baseline",
                    model_version="v2",
                    dataset_name="fixture",
                    dataset_version="1",
                    split="test",
                    seed=42,
                    split_strategy="scene_or_image_pair",
                    spatial_overlap_checked=True,
                ),
            )
            report = replace(report, artifacts={"fixed_sample": fixed})
            artifact = ModelArtifact(
                model_name="baseline",
                model_version="v2",
                task="building_damage",
                weights_path=weights,
                weights_sha256=sha,
                training_config=TrainingConfig(
                    seed=42,
                    epochs=1,
                    batch_size=1,
                    learning_rate=0.001,
                    device="cpu",
                ),
                dataset_manifest_path=root / "dataset.json",
                trained_at=datetime(2026, 12, 28, tzinfo=timezone.utc),
            )
            output = root / "models" / "baseline" / "v2"
            manifest = package_model_stage4(
                artifact, _spec(), dict(CLASS_MAP), report, output
            )
            validate_contract(manifest)
            self.assertTrue((output / "model.pt").is_file())
            self.assertTrue((output / "evaluation.json").is_file())
            self.assertTrue((output / "evidence" / "fixed_sample.json").is_file())
            loaded = load_model_manifest(
                output / "model_manifest.json", project_root=root
            )
            self.assertEqual(sha, loaded.weights_sha256)
            self.assertEqual("v2", loaded.model_version)
            with self.assertRaises(Stage4PackageError):
                package_model_stage4(
                    artifact, _spec(), dict(CLASS_MAP), report, output
                )


class C2Stage4PredictionTests(unittest.TestCase):
    def test_predict_delegates_to_frozen_adapter(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            request = _request(root)
            adapter = _FakeAdapter()
            with (
                patch(
                    "remote_image.modules.damage.prediction._find_model_manifest",
                    return_value=(_manifest(), root),
                ),
                patch(
                    "remote_image.modules.damage.prediction._build_adapter",
                    return_value=adapter,
                ),
                patch(
                    "remote_image.modules.damage.prediction.validate_damage_output",
                    return_value=type("Report", (), {"valid": True, "errors": ()})(),
                ),
            ):
                result = predict(request, InferenceOptions(device="cpu"))
            self.assertEqual("baseline", result.model_name)
            self.assertEqual(1, len(adapter.calls))
            self.assertEqual("cpu", adapter.calls[0][1].device)

    def test_predict_generates_candidates_when_footprints_are_absent(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            request = _request(root, footprint=False)
            candidate = root / "model_candidates.gpkg"
            candidate.write_bytes(b"candidates")
            adapter = _FakeAdapter()
            with (
                patch(
                    "remote_image.modules.damage.prediction._find_model_manifest",
                    return_value=(_manifest(), root),
                ),
                patch(
                    "remote_image.modules.damage.prediction._build_adapter",
                    return_value=adapter,
                ),
                patch(
                    "remote_image.modules.damage.prediction._locate_candidates",
                    return_value=candidate,
                ),
                patch(
                    "remote_image.modules.damage.prediction.validate_damage_output",
                    return_value=type("Report", (), {"valid": True, "errors": ()})(),
                ),
            ):
                predict(request, InferenceOptions(device="cpu"))
            effective = adapter.calls[0][0]
            self.assertEqual(candidate, effective.building_footprints)

    def test_predict_rejects_adapter_identity_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            request = _request(root)
            wrong = _FakeAdapter()
            wrong.version = "other"
            with (
                patch(
                    "remote_image.modules.damage.prediction._find_model_manifest",
                    return_value=(_manifest(), root),
                ),
                patch(
                    "remote_image.modules.damage.prediction._build_adapter",
                    return_value=wrong,
                ),
            ):
                with self.assertRaises(PredictionError):
                    predict(request, InferenceOptions(device="cpu"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
