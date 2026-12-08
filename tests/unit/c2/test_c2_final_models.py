from __future__ import annotations

import unittest

try:
    import torch
except ImportError:  # pragma: no cover - optional dependency
    torch = None


@unittest.skipIf(torch is None, "PyTorch is not installed")
class FinalModelContractTests(unittest.TestCase):
    def test_multitask_localizer_outputs_building_and_damage_heads(self) -> None:
        from remote_image.modules.damage.models import DamageResNetUNetMultiTask

        model = DamageResNetUNetMultiTask(pretrained=False)
        model.eval()
        pre = torch.randn(1, 3, 64, 64)
        post = torch.randn(1, 3, 64, 64)
        with torch.inference_mode():
            outputs = model(pre, post)
        self.assertEqual((1, 1, 64, 64), tuple(outputs["building_logits"].shape))
        self.assertEqual((1, 4, 64, 64), tuple(outputs["damage_logits"].shape))

    def test_hierarchical_classifier_outputs_two_heads(self) -> None:
        from remote_image.modules.damage.models import (
            HierarchicalBuildingDamageClassifier,
        )

        model = HierarchicalBuildingDamageClassifier(pretrained=False)
        model.eval()
        pre = torch.randn(2, 3, 64, 64)
        post = torch.randn(2, 3, 64, 64)
        mask = torch.zeros(2, 1, 64, 64)
        mask[:, :, 16:48, 16:48] = 1.0
        with torch.inference_mode():
            outputs = model(pre, post, mask)
        self.assertEqual((2, 2), tuple(outputs["damage_logits"].shape))
        self.assertEqual((2, 3), tuple(outputs["severity_logits"].shape))


if __name__ == "__main__":
    unittest.main(verbosity=2)
