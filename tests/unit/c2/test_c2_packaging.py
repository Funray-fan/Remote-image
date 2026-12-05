from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PACKAGE_ROOT / "src"))

from remote_image.modules.damage.manifest import (  # noqa: E402
    DAMAGE_CLASSES,
    InferenceOptions,
    ModelInputSpec,
    ObjectAggregationSpec,
)
from remote_image.modules.damage.packaging import package_model, sha256_file  # noqa: E402


class C2PackagingTests(unittest.TestCase):
    def test_package_copies_and_hashes_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            weights = root / "source.pt"
            evaluation = root / "evaluation.json"
            output = root / "package"
            weights.write_bytes(b"weights")
            evaluation.write_text('{"status": "computed"}\n', encoding="utf-8")
            spec = ModelInputSpec(
                sensors=("xBD high-resolution optical",),
                bands=("R", "G", "B"),
                pixel_size_min_m=0.1,
                pixel_size_max_m=1.0,
                requires_pre_event=True,
                normalization={"r_mean": 0.0, "r_std": 1.0},
                tile_size_px=512,
                nodata_policy="mask_invalid_pixels",
                status="confirmed",
            )
            aggregation = ObjectAggregationSpec(
                geometry_source="building_footprints",
                id_rule="source_namespace:source_feature_id",
                background_code=255,
                damage_class_map={
                    name: index for index, name in enumerate(DAMAGE_CLASSES)
                },
                confidence_definition="mean_probability_of_selected_class",
                low_confidence_policy="set un-classified and retain score",
            )
            manifest, manifest_path = package_model(
                weights_path=weights,
                spec=spec,
                class_map={name: index for index, name in enumerate(DAMAGE_CLASSES)},
                evaluation_path=evaluation,
                output_dir=output,
                model_name="author",
                model_version="v1",
                task="building_damage",
                default_options=InferenceOptions(
                    tile_size_px=512,
                    overlap_ratio=0.25,
                    confidence_threshold=0.5,
                    device="cuda",
                    batch_size=1,
                ),
                allowed_options={"batch_size": {"min": 1, "max": 16}},
                object_aggregation=aggregation,
                status="confirmed",
            )
            self.assertTrue(manifest_path.is_file())
            self.assertEqual(sha256_file(weights), manifest.weights_sha256)
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual("confirmed", payload["status"])
            self.assertTrue((output / "evaluation.json").is_file())
            self.assertTrue((output / "model_input_spec.json").is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
