from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np


PACKAGE_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PACKAGE_ROOT / "src"))

from remote_image.modules.damage.tiling import merge_probability_tiles, plan_tiles, softmax  # noqa: E402


class C2TilingTests(unittest.TestCase):
    def test_tile_plan_covers_image_edges(self) -> None:
        tiles = plan_tiles(width=1024, height=1024, tile_size_px=512, overlap_ratio=0.25)
        self.assertEqual(9, len(tiles))
        self.assertEqual({0, 384, 512}, {tile.x for tile in tiles})
        self.assertEqual({0, 384, 512}, {tile.y for tile in tiles})
        self.assertTrue(any(tile.is_edge_tile for tile in tiles))

    def test_fusion_averages_overlap_and_covers_every_pixel(self) -> None:
        tiles = plan_tiles(width=4, height=4, tile_size_px=2, overlap_ratio=0.5)
        constant = np.dstack(
            [np.full((2, 2), 0.2), np.full((2, 2), 0.8)]
        ).astype(np.float32)
        fused, covered = merge_probability_tiles(
            (4, 4, 2),
            tiles,
            [constant for _ in tiles],
        )
        self.assertTrue(covered.all())
        np.testing.assert_allclose(fused[..., 0], 0.2, atol=1e-6)
        np.testing.assert_allclose(fused[..., 1], 0.8, atol=1e-6)

    def test_invalid_pixels_do_not_dilute_fusion(self) -> None:
        tiles = plan_tiles(width=2, height=1, tile_size_px=1, overlap_ratio=0.0)
        probabilities = [
            np.array([[[0.9, 0.1]]], dtype=np.float32),
            np.array([[[0.1, 0.9]]], dtype=np.float32),
        ]
        masks = [np.ones((1, 1), dtype=bool), np.zeros((1, 1), dtype=bool)]
        fused, covered = merge_probability_tiles(
            (1, 2, 2), tiles, probabilities, masks
        )
        self.assertEqual((True, False), tuple(covered[0]))
        np.testing.assert_allclose(fused[0, 0], [0.9, 0.1], atol=1e-6)

    def test_softmax_sums_to_one(self) -> None:
        logits = np.array([[1.0, 2.0, 3.0]], dtype=np.float32)
        probabilities = softmax(logits)
        np.testing.assert_allclose(probabilities.sum(axis=1), 1.0, atol=1e-6)


if __name__ == "__main__":
    unittest.main(verbosity=2)
