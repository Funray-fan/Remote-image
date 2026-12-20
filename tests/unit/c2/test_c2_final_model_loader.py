from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PACKAGE_ROOT / "src"))

try:
    import torch
    from torch import nn
except ImportError:  # pragma: no cover - optional dependency
    torch = None
    nn = None


@unittest.skipIf(torch is None, "PyTorch is not installed")
class FinalModelLoaderTests(unittest.TestCase):
    def test_loader_strictly_loads_both_state_dicts(self) -> None:
        from remote_image.modules.damage import final_model_loader

        class TinyLocalizer(nn.Module):
            def __init__(self, pretrained: bool = True) -> None:
                super().__init__()
                self.weight = nn.Parameter(torch.tensor([1.0]))

        class TinyClassifier(nn.Module):
            def __init__(self, pretrained: bool = True) -> None:
                super().__init__()
                self.weight = nn.Parameter(torch.tensor([2.0]))

        original_localizer = final_model_loader.DamageResNetUNetMultiTask
        original_classifier = final_model_loader.HierarchicalBuildingDamageClassifier
        final_model_loader.DamageResNetUNetMultiTask = TinyLocalizer
        final_model_loader.HierarchicalBuildingDamageClassifier = TinyClassifier
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                path = Path(temp_dir) / "model.pt"
                torch.save(
                    {
                        "model_name": "test-model",
                        "model_version": "v1",
                        "localizer_model_class": "DamageResNetUNetMultiTask",
                        "classifier_model_class": (
                            "HierarchicalBuildingDamageClassifier"
                        ),
                        "localizer_state_dict": TinyLocalizer().state_dict(),
                        "classifier_state_dict": TinyClassifier().state_dict(),
                    },
                    path,
                )
                bundle = final_model_loader.load_final_model_bundle(path, "cpu")
        finally:
            final_model_loader.DamageResNetUNetMultiTask = original_localizer
            final_model_loader.HierarchicalBuildingDamageClassifier = (
                original_classifier
            )

        self.assertEqual("test-model", bundle.model_name)
        self.assertEqual("v1", bundle.model_version)
        self.assertFalse(bundle.localizer.training)
        self.assertFalse(bundle.classifier.training)
        self.assertAlmostEqual(1.0, bundle.localizer.weight.item())
        self.assertAlmostEqual(2.0, bundle.classifier.weight.item())

    def test_delivery_manifest_matches_v2_schema(self) -> None:
        import json

        import jsonschema

        manifest_path = (
            PACKAGE_ROOT
            / "models"
            / "manifests"
            / "damage-two-stage-hierarchical-r50-v2.json"
        )
        schema_path = (
            PACKAGE_ROOT
            / "schemas"
            / "v2"
            / "model-manifest.schema.json"
        )
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        jsonschema.validate(manifest, schema)
        self.assertEqual("v1", manifest["model_version"])
        self.assertEqual("no-damage", manifest["class_map"]["0"])
        self.assertEqual("un-classified", manifest["class_map"]["4"])
        self.assertEqual(64, len(manifest["weights_sha256"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
