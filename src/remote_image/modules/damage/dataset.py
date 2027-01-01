"""C2 Stage 4 dataset preparation and leakage checks.

The public v2 ``DatasetBundle`` contract intentionally has no audit field.
``build_dataset`` therefore returns the contract object, while
``audit_dataset`` and ``write_dataset_audit`` provide the separately required
cross-check report and event-isolation list.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any

from remote_image.core.contracts import (
    DatasetBundle,
    DatasetItem,
    DatasetManifest,
    DatasetSplit,
)


SPLIT_NAMES = ("train", "val", "test")


class DatasetBuildError(ValueError):
    """Raised when a frozen dataset would contain leakage or duplicate data."""


@dataclass(frozen=True)
class DatasetAudit:
    """Machine-readable result of C2 dataset cross-checking."""

    dataset_name: str
    dataset_version: str
    status: str
    total_items: int
    split_counts: dict[str, int]
    event_splits: dict[str, str]
    group_counts: dict[str, int]
    scene_counts: dict[str, int]
    image_pair_counts: dict[str, int]
    duplicate_input_sets: tuple[tuple[str, ...], ...]
    warnings: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "dataset_name": self.dataset_name,
            "dataset_version": self.dataset_version,
            "status": self.status,
            "total_items": self.total_items,
            "split_counts": self.split_counts,
            "event_splits": self.event_splits,
            "group_counts": self.group_counts,
            "scene_counts": self.scene_counts,
            "image_pair_counts": self.image_pair_counts,
            "duplicate_input_sets": [
                list(values) for values in self.duplicate_input_sets
            ],
            "warnings": list(self.warnings),
            "checks": {
                "sample_id_unique": "pass",
                "event_isolated": "pass",
                "group_isolated": "pass",
                "scene_isolated": "pass",
                "image_pair_isolated": "pass",
                "duplicate_inputs": "pass",
                "spatial_overlap_checked": (
                    "pass" if not self.warnings else "warning"
                ),
                "all_required_splits_present": "pass",
            },
        }


def _text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DatasetBuildError(f"{name} must be a non-empty string")
    return value.strip()


def _assert_split_isolated(
    key: str,
    owners: dict[str, str],
    value: str,
    split: str,
) -> None:
    previous = owners.setdefault(value, split)
    if previous != split:
        raise DatasetBuildError(
            f"{key}={value!r} appears in both {previous!r} and {split!r}; "
            "this would leak data across frozen splits"
        )


def _input_signature(item: DatasetItem) -> tuple[str, str, str, str]:
    return (
        "" if item.pre_event_path is None else item.pre_event_path.as_posix(),
        item.post_event_path.as_posix(),
        item.label_path.as_posix(),
        "" if item.footprint_path is None else item.footprint_path.as_posix(),
    )


def audit_dataset(manifest: DatasetManifest) -> DatasetAudit:
    """Validate and describe a frozen train/val/test manifest.

    The function rejects duplicate sample IDs, duplicate input tuples, and
    event/group/scene/image-pair leakage. Unexecuted spatial-overlap checks are
    reported as a warning because the v2 manifest can legitimately represent a
    preliminary audit; such a dataset must not be used for a final signed claim.
    """

    if not isinstance(manifest, DatasetManifest):
        raise DatasetBuildError("manifest must be a DatasetManifest")
    _text(manifest.dataset_name, "dataset_name")
    _text(manifest.dataset_version, "dataset_version")
    _text(manifest.source_url, "source_url")
    _text(manifest.license_id, "license_id")
    if not manifest.items:
        raise DatasetBuildError("dataset manifest contains no items")

    owners: dict[str, dict[str, str]] = {
        key: {}
        for key in ("event_id", "group_id", "scene_id", "image_pair_id")
    }
    sample_ids: set[str] = set()
    split_counts = {name: 0 for name in SPLIT_NAMES}
    event_splits: dict[str, str] = {}
    group_counts: dict[str, int] = defaultdict(int)
    scene_counts: dict[str, int] = defaultdict(int)
    image_pair_counts: dict[str, int] = defaultdict(int)
    signatures: dict[tuple[str, str, str, str], str] = {}
    duplicates: list[tuple[str, ...]] = []

    for item in manifest.items:
        if not isinstance(item, DatasetItem):
            raise DatasetBuildError("manifest.items must contain DatasetItem values")
        if item.split not in SPLIT_NAMES:
            raise DatasetBuildError(f"unsupported split {item.split!r}")
        split_counts[item.split] += 1
        for name in (
            "sample_id",
            "event_id",
            "scene_id",
            "image_pair_id",
            "group_id",
            "source",
            "license_id",
        ):
            _text(getattr(item, name), name)
        if item.sample_id in sample_ids:
            raise DatasetBuildError(f"duplicate sample_id {item.sample_id!r}")
        sample_ids.add(item.sample_id)

        _assert_split_isolated(
            "event_id", owners["event_id"], item.event_id, item.split
        )
        _assert_split_isolated(
            "group_id", owners["group_id"], item.group_id, item.split
        )
        _assert_split_isolated(
            "scene_id", owners["scene_id"], item.scene_id, item.split
        )
        _assert_split_isolated(
            "image_pair_id",
            owners["image_pair_id"],
            item.image_pair_id,
            item.split,
        )
        event_splits[item.event_id] = item.split
        group_counts[item.group_id] += 1
        scene_counts[item.scene_id] += 1
        image_pair_counts[item.image_pair_id] += 1

        # Paths in v2 are project-relative, so text equality is the only safe
        # check available without guessing a project root.
        signature = _input_signature(item)
        previous_sample = signatures.setdefault(signature, item.sample_id)
        if previous_sample != item.sample_id:
            duplicates.append((previous_sample, item.sample_id))

    missing = [name for name in SPLIT_NAMES if split_counts[name] == 0]
    if missing:
        raise DatasetBuildError(
            "frozen dataset must contain non-empty train, val and test splits; "
            f"missing: {missing}"
        )
    if duplicates:
        rendered = ", ".join(f"{left}/{right}" for left, right in duplicates[:5])
        raise DatasetBuildError(
            f"duplicate pre/post/label/footprint input sets: {rendered}"
        )

    warnings: list[str] = []
    if not manifest.spatial_overlap_checked:
        warnings.append(
            "spatial_overlap_checked=false; spatial leakage cannot be signed off"
        )
    if manifest.overlap_report_path is None:
        warnings.append(
            "overlap_report_path is null; no independent spatial-overlap report is attached"
        )

    return DatasetAudit(
        dataset_name=manifest.dataset_name,
        dataset_version=manifest.dataset_version,
        status="warning" if warnings else "pass",
        total_items=len(manifest.items),
        split_counts=split_counts,
        event_splits=dict(sorted(event_splits.items())),
        group_counts=dict(sorted(group_counts.items())),
        scene_counts=dict(sorted(scene_counts.items())),
        image_pair_counts=dict(sorted(image_pair_counts.items())),
        duplicate_input_sets=tuple(duplicates),
        warnings=tuple(warnings),
    )


def build_dataset(manifest: DatasetManifest) -> DatasetBundle:
    """Return train/val/test splits after rejecting leakage and duplicates."""

    audit_dataset(manifest)
    splits = {
        name: DatasetSplit(
            name=name,  # type: ignore[arg-type]
            items=tuple(item for item in manifest.items if item.split == name),
        )
        for name in SPLIT_NAMES
    }
    return DatasetBundle(manifest=manifest, splits=splits)


def write_dataset_audit(manifest: DatasetManifest, output_dir: Path) -> dict[str, Path]:
    """Write the cross-check report and the separate event-isolation list."""

    audit = audit_dataset(manifest)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    audit_path = output_dir / "dataset_audit.json"
    event_path = output_dir / "event_split.json"
    audit_path.write_text(
        json.dumps(audit.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    event_payload = {
        "dataset_name": manifest.dataset_name,
        "dataset_version": manifest.dataset_version,
        "events": audit.event_splits,
        "split_counts": audit.split_counts,
    }
    event_path.write_text(
        json.dumps(event_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return {"audit": audit_path, "event_split": event_path}
