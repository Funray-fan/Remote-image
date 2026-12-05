from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np


PACKAGE_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PACKAGE_ROOT / "src"))

from remote_image.modules.damage.inference import InferenceError, run_sliding_window_prediction  # noqa: E402
from remote_image.modules.damage.manifest import InferenceOptions  # noqa: E402


class C2InferenceTests(unittest.TestCase):
    def test_sliding_window_prediction_covers_full_image(self) -> None:
        post = np.zeros((4, 4, 3), dtype=np.float32)
        pre = np.zeros_like(post)
        calls: list[tuple[tuple[int, ...], tuple[int, ...]]] = []

        def fake_forward(pre_batch, post_batch, valid_batch):
            calls.append((pre_batch.shape, post_batch.shape))
            logits = np.zeros(
                (*post_batch.shape[:3], 5),
                dtype=np.float32,
            )
            logits[..., 2] = 4.0
            return logits

        probabilities, covered, tiles = run_sliding_window_prediction(
            pre_image=pre,
            post_image=post,
            valid_mask=None,
            model_forward=fake_forward,
            options=InferenceOptions(
                tile_size_px=2,
                overlap_ratio=0.5,
                confidence_threshold=0.5,
                device="cpu",
                batch_size=4,
            ),
        )
        self.assertEqual(9, len(tiles))
        self.assertTrue(covered.all())
        self.assertTrue(np.allclose(probabilities.sum(axis=-1), 1.0, atol=1e-6))
        self.assertEqual(2, int(np.argmax(probabilities[0, 0])))
        self.assertGreater(float(probabilities[0, 0, 2]), 0.9)
        self.assertGreaterEqual(len(calls), 3)

    def test_invalid_model_shape_is_rejected(self) -> None:
        post = np.zeros((2, 2, 3), dtype=np.float32)

        def bad_forward(pre_batch, post_batch, valid_batch):
            return np.zeros((1, 2, 2, 4), dtype=np.float32)

        with self.assertRaisesRegex(InferenceError, "does not match expected"):
            run_sliding_window_prediction(
                pre_image=None,
                post_image=post,
                valid_mask=None,
                model_forward=bad_forward,
                options=InferenceOptions(
                    tile_size_px=2,
                    overlap_ratio=0.0,
                    device="cpu",
                    batch_size=1,
                ),
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
