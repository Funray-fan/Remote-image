from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PACKAGE_ROOT / "src"))

from remote_image.modules.damage.evaluation import (  # noqa: E402
    EvaluationInputError,
    evaluate_classification,
    read_class_map,
)


class C2EvaluationTests(unittest.TestCase):
    def test_metrics_from_temp_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            labels_path = root / "labels.csv"
            predictions_path = root / "predictions.csv"
            labels_path.write_text(
                "building_id,damage_class\n"
                "b1,no-damage\n"
                "b2,minor-damage\n"
                "b3,major-damage\n"
                "b4,destroyed\n",
                encoding="utf-8",
            )
            predictions_path.write_text(
                "building_id,damage_class\n"
                "b1,no-damage\n"
                "b2,major-damage\n"
                "b3,major-damage\n"
                "b4,destroyed\n",
                encoding="utf-8",
            )
            labels = read_class_map(labels_path)
            predictions = read_class_map(predictions_path)
            report = evaluate_classification(
                labels,
                predictions,
                event_id="event-a",
                model_name="author",
                model_version="v1",
            )
        self.assertEqual(4, report["sample_count"])
        self.assertAlmostEqual(0.75, report["overall"]["accuracy"])
        self.assertAlmostEqual(2 / 3, report["per_class"]["major-damage"]["f1"], places=5)

    def test_missing_prediction_is_rejected(self) -> None:
        with self.assertRaisesRegex(EvaluationInputError, "missing"):
            evaluate_classification(
                {"b1": "no-damage"},
                {},
                event_id="event-a",
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
