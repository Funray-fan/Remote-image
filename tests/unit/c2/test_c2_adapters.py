from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np


PACKAGE_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PACKAGE_ROOT / "src"))

from remote_image.modules.damage.adapters import TorchAdapterError, convert_output_layout  # noqa: E402


class C2AdapterTests(unittest.TestCase):
    def test_nchw_is_converted_to_nhwc(self) -> None:
        array = np.arange(1 * 5 * 2 * 3).reshape(1, 5, 2, 3)
        converted = convert_output_layout(
            array,
            output_layout="nchw",
            output_channels=5,
        )
        self.assertEqual((1, 2, 3, 5), converted.shape)
        self.assertEqual(int(array[0, 2, 1, 0]), int(converted[0, 1, 0, 2]))

    def test_nhwc_is_preserved(self) -> None:
        array = np.zeros((1, 2, 3, 5), dtype=np.float32)
        converted = convert_output_layout(
            array,
            output_layout="nhwc",
            output_channels=5,
        )
        self.assertEqual(array.shape, converted.shape)

    def test_wrong_channel_count_is_rejected(self) -> None:
        with self.assertRaisesRegex(TorchAdapterError, "NCHW output"):
            convert_output_layout(
                np.zeros((1, 4, 2, 3), dtype=np.float32),
                output_layout="nchw",
                output_channels=5,
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
