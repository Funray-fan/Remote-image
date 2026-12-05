from __future__ import annotations

import sys
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PACKAGE_ROOT / "src"))

from remote_image.modules.damage.manifest import ManifestError, ordered_class_names  # noqa: E402


class C2ClassOrderTests(unittest.TestCase):
    def test_class_order_follows_manifest_indices(self) -> None:
        class_map = {
            "no-damage": 0,
            "minor-damage": 1,
            "major-damage": 2,
            "destroyed": 3,
            "un-classified": 4,
        }
        self.assertEqual(tuple(class_map), ordered_class_names(class_map))

    def test_non_contiguous_indices_are_rejected(self) -> None:
        class_map = {
            "no-damage": 0,
            "minor-damage": 1,
            "major-damage": 2,
            "destroyed": 3,
            "un-classified": 9,
        }
        with self.assertRaisesRegex(ManifestError, "contiguous"):
            ordered_class_names(class_map)


if __name__ == "__main__":
    unittest.main(verbosity=2)
