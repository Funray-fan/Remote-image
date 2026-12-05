from __future__ import annotations

import sys
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PACKAGE_ROOT / "src"))

from remote_image.modules.damage.manifest import (  # noqa: E402
    DAMAGE_CLASSES,
    InferenceOptions,
    ManifestError,
    ModelInputSpec,
    ModelManifest,
    ObjectAggregationSpec,
    resolve_inference_options,
)


def make_aggregation_spec() -> ObjectAggregationSpec:
    return ObjectAggregationSpec(
        geometry_source="building_footprints",
        id_rule="source_namespace:source_feature_id",
        background_code=255,
        damage_class_map={name: index for index, name in enumerate(DAMAGE_CLASSES)},
        confidence_definition="mean_probability_of_selected_class",
        low_confidence_policy="set un-classified and retain score",
    )


def make_manifest(**overrides) -> ModelManifest:
    spec = ModelInputSpec(
        sensors=("xBD high-resolution optical",),
        bands=("R", "G", "B"),
        pixel_size_min_m=0.1,
        pixel_size_max_m=1.0,
        requires_pre_event=True,
        normalization={"r_mean": 0.0, "r_std": 1.0},
        tile_size_px=512,
        nodata_policy="mask_invalid_pixels",
    )
    values = {
        "task": "building_damage",
        "model_name": "damage-resnet-fpn-author",
        "model_version": "test-v1",
        "weights_path": "model.pt",
        "weights_sha256": "abc",
        "input_spec": spec,
        "class_map": {name: index for index, name in enumerate(DAMAGE_CLASSES)},
        "default_options": InferenceOptions(
            tile_size_px=512,
            overlap_ratio=0.25,
            confidence_threshold=0.5,
            device="cpu",
            batch_size=1,
        ),
        "allowed_options": {
            "tile_size_px": {"min": 128, "max": 1024},
            "overlap_ratio": {"min": 0.0, "max": 0.75},
            "confidence_threshold": {"min": 0.0, "max": 1.0},
            "batch_size": {"min": 1, "max": 16},
        },
        "object_aggregation": make_aggregation_spec(),
    }
    values.update(overrides)
    return ModelManifest(**values)


class C2ManifestTests(unittest.TestCase):
    def test_overrides_take_precedence(self) -> None:
        manifest = make_manifest()
        resolved = resolve_inference_options(
            manifest,
            {"overlap_ratio": 0.5, "batch_size": 4},
        )
        self.assertEqual(0.5, resolved.overlap_ratio)
        self.assertEqual(4, resolved.batch_size)
        self.assertEqual("cpu", resolved.device)

    def test_override_beyond_manifest_limit_is_rejected(self) -> None:
        manifest = make_manifest()
        with self.assertRaisesRegex(ManifestError, "exceeds max"):
            resolve_inference_options(manifest, {"batch_size": 64})

    def test_invalid_overlap_is_rejected(self) -> None:
        with self.assertRaisesRegex(ManifestError, "overlap_ratio"):
            InferenceOptions(overlap_ratio=1.0)

    def test_confirmed_input_spec_requires_normalization(self) -> None:
        with self.assertRaisesRegex(ManifestError, "requires normalization"):
            ModelInputSpec(
                sensors=("sensor",),
                bands=("R",),
                pixel_size_min_m=0.1,
                pixel_size_max_m=1.0,
                requires_pre_event=True,
                normalization={},
                tile_size_px=512,
                nodata_policy="mask",
                status="confirmed",
            )

    def test_manifest_round_trip(self) -> None:
        manifest = make_manifest()
        loaded = ModelManifest.from_dict(manifest.to_dict())
        self.assertEqual(manifest.model_name, loaded.model_name)
        self.assertEqual(manifest.class_map, loaded.class_map)


if __name__ == "__main__":
    unittest.main(verbosity=2)
