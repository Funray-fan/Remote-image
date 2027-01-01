from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest


PACKAGE_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PACKAGE_ROOT / "src"))

from remote_image.core.contracts import (  # noqa: E402
    DatasetItem,
    DatasetManifest,
    DatasetSplit,
    ModelArtifact,
    TrainingConfig,
)
from remote_image.core.serialization import to_payload  # noqa: E402
from remote_image.core.validation import validate_contract  # noqa: E402
from remote_image.modules.damage.evaluation import (  # noqa: E402
    DetectedObject,
    evaluate_classification,
    evaluate_object_lists,
    match_objects,
)
from remote_image.modules.damage.stage4 import (  # noqa: E402
    _EvaluationIdentity,
    evaluate_end_to_end,
    evaluate_footprint_predictions,
    evaluate_model,
)


class C2Stage4MetricTests(unittest.TestCase):
    def test_zero_denominator_is_null_and_macro_is_blocked(self) -> None:
        labels = {
            "b1": "no-damage",
            "b2": "major-damage",
            "b3": "destroyed",
            "b4": "un-classified",
        }
        predictions = {
            "b1": "no-damage",
            "b2": "major-damage",
            "b3": "destroyed",
            "b4": "un-classified",
        }
        report = evaluate_classification(
            labels, predictions, event_id="event"
        )
        self.assertIsNone(report["per_class"]["minor-damage"]["f1"])
        self.assertIsNone(report["overall"]["macro_f1_damage4"])
        self.assertEqual(1, report["class_distribution"]["un-classified"])
        self.assertTrue(
            any("minor-damage" in item for item in report["warnings"])
        )

    def test_classification_formula_and_damage4_macro(self) -> None:
        labels = {
            "a1": "no-damage",
            "a2": "no-damage",
            "b1": "minor-damage",
            "b2": "minor-damage",
            "c1": "major-damage",
            "c2": "major-damage",
            "d1": "destroyed",
            "d2": "destroyed",
        }
        predictions = {
            "a1": "no-damage",
            "a2": "minor-damage",
            "b1": "minor-damage",
            "b2": "major-damage",
            "c1": "major-damage",
            "c2": "major-damage",
            "d1": "destroyed",
            "d2": "destroyed",
        }
        report = evaluate_classification(
            labels, predictions, event_id="event"
        )
        minor = report["per_class"]["minor-damage"]
        self.assertEqual(1, minor["tp"])
        self.assertEqual(1, minor["fp"])
        self.assertEqual(1, minor["fn"])
        self.assertAlmostEqual(0.5, minor["precision"])
        self.assertAlmostEqual(0.5, minor["recall"])
        self.assertAlmostEqual(0.5, minor["f1"])
        self.assertAlmostEqual(
            (2 / 3 + 0.5 + 0.8 + 1.0) / 4.0,
            report["overall"]["macro_f1_damage4"],
            places=6,
        )

    def test_geometry_mismatch_is_fn_plus_fp_and_keeps_unclassified(self) -> None:
        truth = (
            DetectedObject("truth-1", "destroyed", [0, 0, 10, 10], "image-1"),
        )
        predictions = (
            DetectedObject(
                "pred-1", "un-classified", [0, 0, 10, 10], "image-1"
            ),
        )
        result = evaluate_object_lists(truth, predictions, iou_threshold=0.5)
        self.assertEqual(1, result["metrics"]["localization_f1"])
        self.assertEqual(1, result["metrics"]["classification_fp"])
        self.assertEqual(1, result["metrics"]["classification_fn"])
        self.assertEqual(
            1, result["per_class"]["destroyed"]["fn"]
        )
        self.assertEqual(
            1, result["per_class"]["un-classified"]["fp"]
        )
        self.assertEqual(1, result["prediction_count"] if "prediction_count" in result else result["metrics"]["prediction_count"])

    def test_one_to_one_matching_does_not_reuse_a_prediction(self) -> None:
        truth = (
            DetectedObject("truth-a", "minor-damage", [0, 0, 10, 10]),
            DetectedObject("truth-b", "major-damage", [0, 0, 10, 10]),
        )
        predictions = (
            DetectedObject("pred-a", "minor-damage", [0, 0, 10, 10]),
        )
        matched = match_objects(truth, predictions, iou_threshold=0.5)
        self.assertEqual(1, len(matched.matches))
        self.assertEqual(1, len(matched.unmatched_truth))
        self.assertEqual(0, len(matched.unmatched_predictions))

    def test_incomplete_damage4_cannot_pass_target(self) -> None:
        labels = {
            "b1": "no-damage",
            "b2": "major-damage",
            "b3": "destroyed",
        }
        report = evaluate_footprint_predictions(
            labels,
            dict(labels),
            identity=_EvaluationIdentity(
                model_name="baseline",
                model_version="v1",
                dataset_name="fixture",
                dataset_version="1",
                split="test",
                seed=42,
                split_strategy="scene_or_image_pair",
                spatial_overlap_checked=True,
            ),
        )
        checks = {item.name: item for item in report.checks}
        self.assertEqual("warning", checks["damage4_class_completeness"].status)
        self.assertIsNone(checks["macro_f1_damage4_target"].actual)
        self.assertEqual("warning", report.status)


class C2Stage4ArtifactTests(unittest.TestCase):
    def _manifest(
        self,
        root: Path,
        *,
        label_path: Path,
        sample_id: str = "sample-1",
    ) -> DatasetManifest:
        items = []
        for split in ("train", "val", "test"):
            items.append(
                DatasetItem(
                    sample_id=sample_id if split == "test" else f"{split}-sample",
                    event_id=f"event-{split}",
                    scene_id=f"scene-{split}",
                    image_pair_id=f"pair-{split}",
                    group_id=f"group-{split}",
                    split=split,  # type: ignore[arg-type]
                    pre_event_path=Path(f"data/{split}/pre.png"),
                    post_event_path=Path(f"data/{split}/post.png"),
                    label_path=label_path if split == "test" else Path(f"data/{split}/label.csv"),
                    footprint_path=None,
                    source="fixture",
                    license_id="fixture-only",
                )
            )
        return DatasetManifest(
            dataset_name="fixture-dataset",
            dataset_version="1",
            items=tuple(items),
            source_url="https://example.invalid/fixture",
            license_id="fixture-only",
            spatial_overlap_checked=True,
            overlap_report_path=Path("reports/overlap.json"),
        )

    def _artifact(self, manifest_path: Path, root: Path) -> ModelArtifact:
        return ModelArtifact(
            model_name="baseline",
            model_version="v1",
            task="building_damage",
            weights_path=root / "model.pt",
            weights_sha256="0" * 64,
            training_config=TrainingConfig(
                seed=42,
                epochs=1,
                batch_size=1,
                learning_rate=0.001,
                device="cpu",
            ),
            dataset_manifest_path=manifest_path,
            trained_at=datetime(2026, 12, 28, tzinfo=timezone.utc),
        )

    def test_evaluate_model_reads_frozen_sidecar_and_validates_report(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            label = root / "label.csv"
            label.write_text(
                "building_id,damage_class\n"
                "b1,no-damage\n"
                "b2,minor-damage\n"
                "b3,major-damage\n"
                "b4,destroyed\n",
                encoding="utf-8",
            )
            manifest = self._manifest(root, label_path=label)
            manifest_path = root / "manifest.json"
            manifest_path.write_text(
                json.dumps(to_payload(manifest), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            prediction_dir = root / "predictions" / "baseline" / "v1" / "test"
            prediction_dir.mkdir(parents=True)
            (prediction_dir / "sample-1.csv").write_text(
                "building_id,damage_class\n"
                "b1,no-damage\n"
                "b2,major-damage\n"
                "b3,major-damage\n"
                "b4,destroyed\n",
                encoding="utf-8",
            )
            artifact = self._artifact(manifest_path, root)
            split = DatasetSplit(name="test", items=(manifest.items[2],))
            report = evaluate_model(artifact, split)
            validate_contract(report)
            self.assertEqual("given_footprints", report.metrics["evaluation_mode"])
            self.assertEqual(4, report.sample_count)
            self.assertAlmostEqual(0.75, report.metrics["building_accuracy"])

    def test_evaluate_end_to_end_writes_matches_and_misses(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            label = root / "objects.json"
            label.write_text(
                json.dumps(
                    {
                        "objects": [
                            {
                                "object_id": "b1",
                                "damage_class": "minor-damage",
                                "bbox": [0, 0, 10, 10],
                            },
                            {
                                "object_id": "b2",
                                "damage_class": "destroyed",
                                "bbox": [20, 0, 30, 10],
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            manifest = self._manifest(root, label_path=label)
            manifest_path = root / "manifest.json"
            manifest_path.write_text(
                json.dumps(to_payload(manifest), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            prediction_dir = root / "predictions" / "baseline" / "v1" / "test"
            prediction_dir.mkdir(parents=True)
            (prediction_dir / "sample-1.json").write_text(
                json.dumps(
                    {
                        "objects": [
                            {
                                "object_id": "p1",
                                "damage_class": "major-damage",
                                "bbox": [0, 0, 10, 10],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            artifact = self._artifact(manifest_path, root)
            split = DatasetSplit(name="test", items=(manifest.items[2],))
            output = root / "evaluation"
            report = evaluate_end_to_end(artifact, split, output)
            validate_contract(report)
            self.assertEqual("end_to_end", report.metrics["evaluation_mode"])
            self.assertEqual(1, report.metrics["localization_tp"])
            self.assertEqual(1, report.metrics["localization_fn"])
            self.assertEqual(1, report.metrics["classification_fp"])
            self.assertEqual(2, report.metrics["classification_fn"])
            self.assertTrue((output / "evaluation.json").is_file())
            self.assertTrue((output / "matches.csv").is_file())
            self.assertTrue((output / "misses.svg").is_file())
            table = (output / "matches.csv").read_text(encoding="utf-8-sig")
            self.assertIn("class_mismatch", table)
            self.assertIn("missed_truth", table)


if __name__ == "__main__":
    unittest.main(verbosity=2)
