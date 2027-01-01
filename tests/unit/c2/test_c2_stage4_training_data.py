from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest


PACKAGE_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PACKAGE_ROOT / "src"))

from remote_image.core.contracts import DatasetItem, DatasetSplit  # noqa: E402
from remote_image.modules.damage.training import (  # noqa: E402
    TrainingError,
    _dataset_records,
    extract_building_records,
)


def _item(label: Path, root: Path, *, with_pre: bool = True) -> DatasetItem:
    pre = root / "pre.png"
    post = root / "post.png"
    pre.write_bytes(b"pre")
    post.write_bytes(b"post")
    return DatasetItem(
        sample_id="sample-1",
        event_id="event-a",
        scene_id="scene-1",
        image_pair_id="pair-1",
        group_id="group-1",
        split="train",
        pre_event_path=pre if with_pre else None,
        post_event_path=post,
        label_path=label,
        footprint_path=None,
        source="fixture",
        license_id="fixture-only",
    )


class C2Stage4TrainingDataTests(unittest.TestCase):
    def test_extract_xbd_json_keeps_unclassified_for_counting(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            label = root / "labels.json"
            label.write_text(
                json.dumps(
                    {
                        "features": {
                            "xy": [
                                {
                                    "properties": {
                                        "feature_type": "building",
                                        "uid": "b1",
                                        "subtype": "minor-damage",
                                    },
                                    "wkt": "POLYGON ((0 0, 10 0, 10 10, 0 10, 0 0))",
                                },
                                {
                                    "properties": {
                                        "feature_type": "building",
                                        "uid": "b2",
                                        "subtype": "unclassified",
                                    },
                                    "wkt": "POLYGON ((20 0, 30 0, 30 10, 20 10, 20 0))",
                                },
                            ]
                        }
                    }
                ),
                encoding="utf-8",
            )
            records = extract_building_records(_item(label, root))
            self.assertEqual(["minor-damage", "un-classified"], [r.damage_class for r in records])
            self.assertEqual("b1", records[0].building_id)

    def test_unclassified_is_excluded_from_training_records(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            label = root / "objects.json"
            label.write_text(
                json.dumps(
                    {
                        "objects": [
                            {
                                "object_id": "b1",
                                "damage_class": "major-damage",
                                "bbox": [0, 0, 10, 10],
                            },
                            {
                                "object_id": "b2",
                                "damage_class": "un-classified",
                                "bbox": [20, 0, 30, 10],
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            split = DatasetSplit(name="train", items=(_item(label, root),))
            records, excluded = _dataset_records(split)
            self.assertEqual(["b1"], [r.building_id for r in records])
            self.assertEqual(1, excluded)

    def test_training_requires_pre_event_image(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            label = root / "objects.json"
            label.write_text(
                json.dumps(
                    {
                        "objects": [
                            {
                                "object_id": "b1",
                                "damage_class": "destroyed",
                                "bbox": [0, 0, 10, 10],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            item = _item(label, root, with_pre=False)
            item = DatasetItem(
                **{**item.__dict__, "pre_event_path": None}
            )
            with self.assertRaisesRegex(TrainingError, "pre_event_path"):
                _dataset_records(DatasetSplit(name="train", items=(item,)))

    def test_invalid_damage_class_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            label = root / "objects.json"
            label.write_text(
                json.dumps(
                    {
                        "objects": [
                            {
                                "object_id": "b1",
                                "damage_class": "bad-class",
                                "bbox": [0, 0, 10, 10],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(TrainingError, "invalid damage class"):
                extract_building_records(_item(label, root))


if __name__ == "__main__":
    unittest.main(verbosity=2)
