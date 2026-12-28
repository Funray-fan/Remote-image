from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest


PACKAGE_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PACKAGE_ROOT / "src"))

from remote_image.core.contracts import DatasetItem, DatasetManifest  # noqa: E402
from remote_image.modules.damage.dataset import (  # noqa: E402
    DatasetBuildError,
    audit_dataset,
    build_dataset,
    write_dataset_audit,
)


def _item(
    sample_id: str,
    event_id: str,
    split: str,
    *,
    group_id: str | None = None,
    scene_id: str | None = None,
    pair_id: str | None = None,
    post_event: str | None = None,
) -> DatasetItem:
    return DatasetItem(
        sample_id=sample_id,
        event_id=event_id,
        scene_id=scene_id or f"scene-{sample_id}",
        image_pair_id=pair_id or f"pair-{sample_id}",
        group_id=group_id or f"group-{sample_id}",
        split=split,  # type: ignore[arg-type]
        pre_event_path=Path(f"data/{sample_id}/pre.png"),
        post_event_path=Path(post_event or f"data/{sample_id}/post.png"),
        label_path=Path(f"data/{sample_id}/label.csv"),
        footprint_path=None,
        source="xBD fixture",
        license_id="CC-BY-4.0",
    )


def _manifest(items: tuple[DatasetItem, ...], *, spatial: bool = True) -> DatasetManifest:
    return DatasetManifest(
        dataset_name="fixture",
        dataset_version="1",
        items=items,
        source_url="https://example.invalid/data",
        license_id="CC-BY-4.0",
        spatial_overlap_checked=spatial,
        overlap_report_path=Path("reports/overlap.json") if spatial else None,
    )


class C2Stage4DatasetTests(unittest.TestCase):
    def test_build_dataset_returns_frozen_splits_and_writes_reports(self) -> None:
        manifest = _manifest(
            (
                _item("train-1", "event-train", "train"),
                _item("val-1", "event-val", "val"),
                _item("test-1", "event-test", "test"),
            )
        )
        bundle = build_dataset(manifest)
        self.assertEqual(1, len(bundle.splits["train"].items))
        self.assertEqual(1, len(bundle.splits["val"].items))
        self.assertEqual(1, len(bundle.splits["test"].items))
        self.assertEqual("pass", audit_dataset(manifest).status)

        with tempfile.TemporaryDirectory() as temp_dir:
            paths = write_dataset_audit(manifest, Path(temp_dir))
            audit = json.loads(paths["audit"].read_text(encoding="utf-8"))
            events = json.loads(paths["event_split"].read_text(encoding="utf-8"))
            self.assertEqual("pass", audit["status"])
            self.assertEqual("test", events["events"]["event-test"])

    def test_event_crossing_splits_is_rejected(self) -> None:
        manifest = _manifest(
            (
                _item("train-1", "same-event", "train"),
                _item("val-1", "event-val", "val"),
                _item("test-1", "same-event", "test"),
            )
        )
        with self.assertRaisesRegex(DatasetBuildError, "event_id"):
            build_dataset(manifest)

    def test_group_crossing_splits_is_rejected(self) -> None:
        manifest = _manifest(
            (
                _item("train-1", "event-train", "train", group_id="shared-group"),
                _item("val-1", "event-val", "val"),
                _item(
                    "test-1",
                    "event-test",
                    "test",
                    group_id="shared-group",
                ),
            )
        )
        with self.assertRaisesRegex(DatasetBuildError, "group_id"):
            build_dataset(manifest)

    def test_duplicate_input_set_is_rejected(self) -> None:
        manifest = _manifest(
            (
                _item("train-1", "event-train", "train", post_event="shared/post.png"),
                _item("val-1", "event-val", "val"),
                _item("test-1", "event-test", "test", post_event="shared/post.png"),
            )
        )
        # The post path is duplicated, but the full pre/post/label/footprint
        # signature also differs through pre and label. Repeat all paths.
        duplicated = DatasetItem(
            sample_id="test-2",
            event_id="event-test",
            scene_id="scene-test-2",
            image_pair_id="pair-test-2",
            group_id="group-test-2",
            split="test",
            pre_event_path=manifest.items[0].pre_event_path,
            post_event_path=manifest.items[0].post_event_path,
            label_path=manifest.items[0].label_path,
            footprint_path=None,
            source="xBD fixture",
            license_id="CC-BY-4.0",
        )
        manifest = DatasetManifest(
            dataset_name=manifest.dataset_name,
            dataset_version=manifest.dataset_version,
            items=manifest.items + (duplicated,),
            source_url=manifest.source_url,
            license_id=manifest.license_id,
            spatial_overlap_checked=True,
            overlap_report_path=Path("reports/overlap.json"),
        )
        with self.assertRaisesRegex(DatasetBuildError, "duplicate"):
            build_dataset(manifest)

    def test_missing_test_split_is_rejected(self) -> None:
        manifest = _manifest(
            (
                _item("train-1", "event-train", "train"),
                _item("val-1", "event-val", "val"),
            )
        )
        with self.assertRaisesRegex(DatasetBuildError, "test"):
            build_dataset(manifest)

    def test_unchecked_spatial_overlap_is_warning(self) -> None:
        manifest = _manifest(
            (
                _item("train-1", "event-train", "train"),
                _item("val-1", "event-val", "val"),
                _item("test-1", "event-test", "test"),
            ),
            spatial=False,
        )
        audit = audit_dataset(manifest)
        self.assertEqual("warning", audit.status)
        self.assertTrue(any("spatial_overlap_checked" in item for item in audit.warnings))


if __name__ == "__main__":
    unittest.main(verbosity=2)
