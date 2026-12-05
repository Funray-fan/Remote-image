from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np


PACKAGE_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PACKAGE_ROOT / "src"))

from remote_image.modules.damage.building_aggregation import (  # noqa: E402
    aggregate_hard_classes,
    aggregate_probability_scores,
)


class C2AggregationTests(unittest.TestCase):
    def test_mean_probability_selects_highest_class(self) -> None:
        probabilities = np.array(
            [
                [[0.8, 0.1, 0.05, 0.03, 0.02], [0.6, 0.2, 0.1, 0.05, 0.05]],
                [[0.7, 0.1, 0.1, 0.05, 0.05], [0.5, 0.1, 0.2, 0.1, 0.1]],
            ],
            dtype=np.float32,
        )
        result = aggregate_probability_scores(
            probabilities,
            np.ones((2, 2), dtype=bool),
            confidence_threshold=0.5,
        )
        self.assertEqual("no-damage", result.damage_class)
        self.assertAlmostEqual(0.65, result.confidence or -1, places=5)
        self.assertEqual(4, result.valid_pixel_count)

    def test_low_confidence_retains_score(self) -> None:
        scores = np.array([0.3, 0.28, 0.2, 0.12, 0.1], dtype=np.float32)
        result = aggregate_probability_scores(
            scores,
            np.ones((4, 4), dtype=bool),
            confidence_threshold=0.5,
        )
        self.assertEqual("un-classified", result.damage_class)
        self.assertAlmostEqual(0.3, result.confidence or -1, places=5)
        self.assertEqual("BELOW_CONFIDENCE_THRESHOLD", result.reason)

    def test_no_valid_pixels_has_null_confidence(self) -> None:
        scores = np.array([0.2, 0.2, 0.2, 0.2, 0.2], dtype=np.float32)
        result = aggregate_probability_scores(
            scores,
            np.zeros((4, 4), dtype=bool),
            confidence_threshold=0.5,
        )
        self.assertEqual("un-classified", result.damage_class)
        self.assertIsNone(result.confidence)
        self.assertEqual("NO_VALID_PIXELS", result.reason)

    def test_valid_fraction_uses_building_area(self) -> None:
        scores = np.array([0.7, 0.1, 0.1, 0.05, 0.05], dtype=np.float32)
        footprint = np.zeros((2, 2), dtype=bool)
        footprint[:, 0] = True
        valid = np.zeros((2, 2), dtype=bool)
        valid[0, 0] = True
        result = aggregate_probability_scores(
            scores,
            valid,
            footprint_mask=footprint,
            confidence_threshold=0.5,
        )
        self.assertAlmostEqual(0.5, result.valid_pixel_fraction)

    def test_hard_class_vote_reports_vote_share(self) -> None:
        hard = np.array([[0, 0, 3, 3], [3, 0, 3, 3]])
        result = aggregate_hard_classes(
            hard,
            np.ones((2, 4), dtype=bool),
            confidence_threshold=0.5,
        )
        self.assertEqual("destroyed", result.damage_class)
        self.assertAlmostEqual(0.625, result.confidence or -1, places=5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
