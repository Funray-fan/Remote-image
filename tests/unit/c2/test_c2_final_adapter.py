from __future__ import annotations

import sys
import unittest
import json
from pathlib import Path

import numpy as np

try:
    import torch
except ImportError:  # pragma: no cover - optional dependency
    torch = None


PACKAGE_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PACKAGE_ROOT / "src"))

from remote_image.modules.damage.final_adapter import (  # noqa: E402
    FinalAdapterError,
    _crs_equivalent,
    choose_damage_class,
)


CLASS_BY_INDEX = {
    0: "no-damage",
    1: "minor-damage",
    2: "major-damage",
    3: "destroyed",
    4: "un-classified",
}


class FinalAdapterTests(unittest.TestCase):
    def test_no_damage_uses_no_damage_head(self) -> None:
        prediction = choose_damage_class(
            np.array([0.8, 0.2]),
            np.array([0.1, 0.2, 0.7]),
            confidence_threshold=0.3,
            class_by_index=CLASS_BY_INDEX,
        )
        self.assertEqual("no-damage", prediction["damage_class"])
        self.assertAlmostEqual(0.8, prediction["confidence"])

    def test_damaged_combines_both_heads(self) -> None:
        prediction = choose_damage_class(
            np.array([0.1, 0.9]),
            np.array([0.1, 0.2, 0.7]),
            confidence_threshold=0.3,
            class_by_index=CLASS_BY_INDEX,
        )
        self.assertEqual("destroyed", prediction["damage_class"])
        self.assertAlmostEqual(0.63, prediction["confidence"])

    def test_low_confidence_becomes_unclassified(self) -> None:
        prediction = choose_damage_class(
            np.array([0.49, 0.51]),
            np.array([0.34, 0.33, 0.33]),
            confidence_threshold=0.5,
            class_by_index=CLASS_BY_INDEX,
        )
        self.assertEqual("un-classified", prediction["damage_class"])
        self.assertEqual("BELOW_CONFIDENCE_THRESHOLD", prediction["reason"])

    def test_invalid_probability_shape_is_rejected(self) -> None:
        with self.assertRaises(FinalAdapterError):
            choose_damage_class(
                np.array([1.0]),
                np.array([0.2, 0.3, 0.5]),
                confidence_threshold=0.3,
                class_by_index=CLASS_BY_INDEX,
            )

    def test_crs84_and_epsg4326_are_equivalent(self) -> None:
        class FakeCrs:
            def __init__(self, epsg: int) -> None:
                self.epsg = epsg

            def equals(self, other: object) -> bool:
                return False

            def to_epsg(self) -> int:
                return self.epsg

        self.assertTrue(_crs_equivalent(FakeCrs(4326), FakeCrs(4326)))
        self.assertFalse(_crs_equivalent(FakeCrs(4326), FakeCrs(3857)))

    @unittest.skipIf(torch is None, "PyTorch is not installed")
    def test_prepared_image_is_chw_without_extra_batch_dimension(self) -> None:
        from remote_image.modules.damage.final_adapter import (
            HierarchicalDamageAdapter,
        )

        adapter = object.__new__(HierarchicalDamageAdapter)
        adapter.crop_size_px = 160
        image = np.zeros((32, 48, 3), dtype=np.uint8)
        mean = torch.zeros((3, 1, 1))
        std = torch.ones((3, 1, 1))
        prepared = adapter._prepare_image(image, 1.0 / 255.0, mean, std)
        self.assertEqual((3, 160, 160), tuple(prepared.shape))

    def test_real_acceptance_expected_output_is_fixed(self) -> None:
        path = (
            PACKAGE_ROOT
            / "tests"
            / "fixtures"
            / "c2_acceptance"
            / "expected_output.json"
        )
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(2, payload["building_count"])
        self.assertEqual(
            ["C2-BLD-001", "C2-BLD-002"],
            [item["building_id"] for item in payload["expected_buildings"]],
        )
        self.assertEqual(
            ["no-damage", "no-damage"],
            [item["damage_class"] for item in payload["expected_buildings"]],
        )
        self.assertEqual(
            {"damage_vector", "tile_index", "metadata"},
            set(payload["expected_artifact_keys"]),
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
