"""C2 Stage 4 hierarchical classifier training for frozen event splits.

The public ``train_model`` contract intentionally has no experiment-strategy
field. Stage 4 experiments are therefore selected by the explicit CLI or by
``REMOTE_IMAGE_C2_TRAIN_STRATEGY`` and use one of three isolated strategies:

``baseline``
    uniform sampling and unweighted loss;
``class_weight``
    uniform sampling and inverse-frequency loss weights;
``balanced_sampling``
    event/class-balanced sampling and unweighted loss.

The test split is never read by this module.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import random
from typing import Any, Mapping

from remote_image.core.contracts import (
    DatasetBundle,
    DatasetItem,
    DatasetSplit,
    ModelArtifact,
    TrainingConfig,
)
from remote_image.core.serialization import to_payload


STRATEGIES = ("baseline", "class_weight", "balanced_sampling")
TRAIN_CLASSES = (
    "no-damage",
    "minor-damage",
    "major-damage",
    "destroyed",
)
CLASS_TO_INDEX = {name: index for index, name in enumerate(TRAIN_CLASSES)}
IMAGENET_MEAN = (0.485, 0.456, 0.406)
IMAGENET_STD = (0.229, 0.224, 0.225)


class TrainingError(ValueError):
    """Raised when a frozen dataset cannot be used for Stage 4 training."""


@dataclass(frozen=True)
class BuildingRecord:
    sample_id: str
    event_id: str
    building_id: str
    damage_class: str
    geometry_spec: Any
    pre_event_path: Path
    post_event_path: Path


@dataclass(frozen=True)
class TrainingRunOptions:
    strategy: str
    output_dir: Path
    model_name: str = "damage-stage4-hierarchical-r50"
    model_version: str | None = None
    base_checkpoint: Path | None = None
    crop_size: int = 128
    context_ratio: float = 0.30
    image_cache_size: int = 16
    amp: bool = False
    max_steps: int | None = None
    pretrained_without_base: bool = False


def _project_root() -> Path:
    start = Path.cwd().resolve()
    for parent in (start, *start.parents):
        if (parent / "pyproject.toml").is_file():
            return parent
    code_root = Path(__file__).resolve().parents[4]
    if (code_root / "pyproject.toml").is_file():
        return code_root
    raise TrainingError("cannot locate project root containing pyproject.toml")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _normalize_class(value: str) -> str:
    value = str(value).strip().lower()
    return "un-classified" if value == "unclassified" else value


def _records_from_objects(
    payload: Mapping[str, Any],
    item: DatasetItem,
    label_path: Path,
) -> list[BuildingRecord]:
    records = payload.get("objects")
    if not isinstance(records, list):
        raise TrainingError(f"{label_path}: expected an 'objects' list")
    parsed: list[BuildingRecord] = []
    seen: set[str] = set()
    for index, record in enumerate(records):
        if not isinstance(record, Mapping):
            raise TrainingError(f"{label_path}: objects[{index}] must be an object")
        building_id = str(
            record.get("object_id")
            or record.get("building_id")
            or record.get("id")
            or ""
        ).strip()
        damage_class = _normalize_class(record.get("damage_class") or "")
        if not building_id or building_id in seen:
            raise TrainingError(
                f"{label_path}: objects[{index}] has an empty or duplicate building ID"
            )
        seen.add(building_id)
        if "geometry" in record:
            geometry_spec = record["geometry"]
        elif "bbox" in record:
            geometry_spec = {"bbox": record["bbox"]}
        elif "wkt" in record:
            geometry_spec = {"wkt": record["wkt"]}
        else:
            raise TrainingError(
                f"{label_path}: objects[{index}] has no geometry, bbox or wkt"
            )
        parsed.append(
            BuildingRecord(
                sample_id=item.sample_id,
                event_id=item.event_id,
                building_id=building_id,
                damage_class=damage_class,
                geometry_spec=geometry_spec,
                pre_event_path=item.pre_event_path or item.post_event_path,
                post_event_path=item.post_event_path,
            )
        )
    return parsed


def _records_from_xbd_json(
    payload: Mapping[str, Any],
    item: DatasetItem,
    label_path: Path,
) -> list[BuildingRecord]:
    features = payload.get("features")
    if not isinstance(features, Mapping) or not isinstance(features.get("xy"), list):
        raise TrainingError(f"{label_path}: expected features.xy")
    parsed: list[BuildingRecord] = []
    seen: set[str] = set()
    for index, feature in enumerate(features["xy"]):
        if not isinstance(feature, Mapping):
            raise TrainingError(f"{label_path}: features.xy[{index}] must be an object")
        properties = feature.get("properties")
        if not isinstance(properties, Mapping):
            raise TrainingError(f"{label_path}: features.xy[{index}] lacks properties")
        if properties.get("feature_type") != "building":
            continue
        building_id = str(properties.get("uid") or "").strip()
        damage_class = _normalize_class(properties.get("subtype") or "")
        wkt = str(feature.get("wkt") or "").strip()
        if not building_id or building_id in seen or not wkt:
            raise TrainingError(
                f"{label_path}: features.xy[{index}] has invalid building identity or geometry"
            )
        seen.add(building_id)
        parsed.append(
            BuildingRecord(
                sample_id=item.sample_id,
                event_id=item.event_id,
                building_id=building_id,
                damage_class=damage_class,
                geometry_spec={"wkt": wkt},
                pre_event_path=item.pre_event_path or item.post_event_path,
                post_event_path=item.post_event_path,
            )
        )
    return parsed


def _records_from_feature_collection(
    payload: Mapping[str, Any],
    item: DatasetItem,
    label_path: Path,
) -> list[BuildingRecord]:
    parsed: list[BuildingRecord] = []
    seen: set[str] = set()
    for index, feature in enumerate(payload.get("features") or []):
        if not isinstance(feature, Mapping):
            raise TrainingError(f"{label_path}: feature[{index}] must be an object")
        properties = feature.get("properties") or {}
        building_id = str(
            properties.get("building_id")
            or properties.get("object_id")
            or ""
        ).strip()
        damage_class = _normalize_class(properties.get("damage_class") or "")
        if not building_id or building_id in seen or feature.get("geometry") is None:
            raise TrainingError(
                f"{label_path}: feature[{index}] has invalid ID or missing geometry"
            )
        seen.add(building_id)
        parsed.append(
            BuildingRecord(
                sample_id=item.sample_id,
                event_id=item.event_id,
                building_id=building_id,
                damage_class=damage_class,
                geometry_spec=feature["geometry"],
                pre_event_path=item.pre_event_path or item.post_event_path,
                post_event_path=item.post_event_path,
            )
        )
    return parsed


def _read_csv_label_rows(
    path: Path,
) -> tuple[bool, list[tuple[str, str, str, Any]]]:
    rows: list[tuple[str, str, str, Any]] = []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fields = set(reader.fieldnames or [])
        if not {"building_id", "damage_class"} <= fields:
            raise TrainingError(f"{path}: CSV requires building_id and damage_class")
        has_image_id = "image_id" in fields
        for row in reader:
            if "wkt" in row:
                geometry_spec = {"wkt": row["wkt"]}
            elif {"xmin", "ymin", "xmax", "ymax"} <= fields:
                geometry_spec = {
                    "bbox": [
                        float(row["xmin"]),
                        float(row["ymin"]),
                        float(row["xmax"]),
                        float(row["ymax"]),
                    ]
                }
            else:
                raise TrainingError(
                    f"{path}: CSV requires wkt or xmin/ymin/xmax/ymax"
                )
            rows.append(
                (
                    str(row.get("image_id") or "").strip(),
                    row["building_id"].strip(),
                    _normalize_class(row["damage_class"]),
                    geometry_spec,
                )
            )
    return has_image_id, rows


def extract_building_records(item: DatasetItem) -> list[BuildingRecord]:
    """Read one standardized object-label file without importing PyTorch."""

    path = Path(item.label_path)
    if not path.is_file():
        raise TrainingError(f"label file does not exist: {path}")
    if path.suffix.lower() in {".json", ".geojson"}:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, Mapping):
            raise TrainingError(f"{path}: label JSON must be an object")
        if isinstance(payload.get("objects"), list):
            records = _records_from_objects(payload, item, path)
        elif payload.get("type") == "FeatureCollection":
            records = _records_from_feature_collection(payload, item, path)
        elif isinstance(payload.get("features"), Mapping):
            records = _records_from_xbd_json(payload, item, path)
        else:
            raise TrainingError(
                f"{path}: unsupported label JSON; expected xBD, FeatureCollection or objects"
            )
    elif path.suffix.lower() == ".csv":
        records = []
        has_image_id, rows = _read_csv_label_rows(path)
        for image_id, building_id, damage_class, geometry_spec in rows:
            if has_image_id and image_id != item.sample_id:
                continue
            records.append(
                BuildingRecord(
                    sample_id=item.sample_id,
                    event_id=item.event_id,
                    building_id=building_id,
                    damage_class=damage_class,
                    geometry_spec=geometry_spec,
                    pre_event_path=item.pre_event_path or item.post_event_path,
                    post_event_path=item.post_event_path,
                )
            )
    else:
        raise TrainingError(f"unsupported label file: {path}")

    valid_classes = set(TRAIN_CLASSES) | {"un-classified"}
    for record in records:
        if record.damage_class not in valid_classes:
            raise TrainingError(
                f"{record.sample_id}/{record.building_id}: invalid damage class "
                f"{record.damage_class!r}"
            )
    return records


def _resolve_geometry(spec: Any):
    try:
        from shapely.geometry import box, shape
        from shapely import wkt
    except ImportError as exc:
        raise TrainingError(
            "Shapely is required to rasterize building geometries"
        ) from exc
    if isinstance(spec, Mapping):
        if "wkt" in spec:
            geometry = wkt.loads(str(spec["wkt"]))
        elif "bbox" in spec:
            x0, y0, x1, y1 = spec["bbox"]
            geometry = box(float(x0), float(y0), float(x1), float(y1))
        elif "type" in spec:
            geometry = shape(spec)
        else:
            raise TrainingError("unsupported geometry mapping")
    elif isinstance(spec, Mapping) is False and hasattr(spec, "bounds"):
        geometry = spec
    else:
        raise TrainingError("unsupported geometry value")
    if geometry.is_empty or geometry.geom_type not in {"Polygon", "MultiPolygon"}:
        raise TrainingError("building geometry must be a non-empty polygon")
    return geometry


def _load_image(path: Path) -> Any:
    try:
        import numpy as np
        from PIL import Image
    except ImportError as exc:
        raise TrainingError("NumPy and Pillow are required for training") from exc
    if path.suffix.lower() in {".tif", ".tiff"}:
        try:
            import rasterio
        except ImportError as exc:
            raise TrainingError("rasterio is required for GeoTIFF training inputs") from exc
        with rasterio.open(path) as dataset:
            if dataset.count < 3:
                raise TrainingError(f"{path}: expected at least three RGB bands")
            return np.transpose(dataset.read([1, 2, 3]), (1, 2, 0)).astype(np.uint8)
    with Image.open(path) as image:
        return np.asarray(image.convert("RGB"), dtype=np.uint8)


def _rasterize_geometry(geometry: Any, width: int, height: int, x0: int, y0: int):
    import numpy as np
    from PIL import Image, ImageDraw

    image = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(image)
    polygons = (
        list(geometry.geoms)
        if geometry.geom_type == "MultiPolygon"
        else [geometry]
    )
    for polygon in polygons:
        draw.polygon(
            [(float(x) - x0, float(y) - y0) for x, y in polygon.exterior.coords],
            fill=1,
        )
        for interior in polygon.interiors:
            draw.polygon(
                [(float(x) - x0, float(y) - y0) for x, y in interior.coords],
                fill=0,
            )
    mask = np.asarray(image, dtype=np.uint8)
    if not mask.any():
        raise TrainingError("building geometry produced an empty mask")
    return mask


def _crop_tensor(
    record: BuildingRecord,
    *,
    crop_size: int,
    context_ratio: float,
    augment: bool,
    pre_cache: dict[Path, Any],
    post_cache: dict[Path, Any],
):
    import numpy as np
    from PIL import Image, ImageEnhance
    import torch

    if record.pre_event_path not in pre_cache:
        pre_cache[record.pre_event_path] = _load_image(record.pre_event_path)
    if record.post_event_path not in post_cache:
        post_cache[record.post_event_path] = _load_image(record.post_event_path)
    pre_full = pre_cache[record.pre_event_path]
    post_full = post_cache[record.post_event_path]
    if pre_full.shape != post_full.shape:
        raise TrainingError(
            f"{record.sample_id}: pre/post image shapes differ for {record.building_id}"
        )
    geometry = _resolve_geometry(record.geometry_spec)
    height, width = pre_full.shape[:2]
    min_x, min_y, max_x, max_y = geometry.bounds
    margin = max(8, int(context_ratio * max(max_x - min_x, max_y - min_y)))
    x0 = max(0, int(math.floor(min_x)) - margin)
    y0 = max(0, int(math.floor(min_y)) - margin)
    x1 = min(width, int(math.ceil(max_x)) + margin + 1)
    y1 = min(height, int(math.ceil(max_y)) + margin + 1)
    if x1 <= x0 or y1 <= y0:
        raise TrainingError(
            f"{record.sample_id}: building {record.building_id} lies outside image bounds"
        )
    pre = pre_full[y0:y1, x0:x1]
    post = post_full[y0:y1, x0:x1]
    mask = _rasterize_geometry(geometry, x1 - x0, y1 - y0, x0, y0)
    pre = np.asarray(
        Image.fromarray(pre).resize((crop_size, crop_size), Image.Resampling.BILINEAR),
        dtype=np.uint8,
    )
    post = np.asarray(
        Image.fromarray(post).resize((crop_size, crop_size), Image.Resampling.BILINEAR),
        dtype=np.uint8,
    )
    mask = np.asarray(
        Image.fromarray(mask).resize((crop_size, crop_size), Image.Resampling.NEAREST),
        dtype=np.uint8,
    )
    if augment:
        brightness = random.uniform(0.95, 1.05)
        contrast = random.uniform(0.95, 1.05)
        pre = np.asarray(
            ImageEnhance.Contrast(
                ImageEnhance.Brightness(Image.fromarray(pre)).enhance(brightness)
            ).enhance(contrast),
            dtype=np.uint8,
        )
        post = np.asarray(
            ImageEnhance.Contrast(
                ImageEnhance.Brightness(Image.fromarray(post)).enhance(brightness)
            ).enhance(contrast),
            dtype=np.uint8,
        )
        if random.random() < 0.5:
            pre, post, mask = (
                np.flip(pre, axis=1),
                np.flip(post, axis=1),
                np.flip(mask, axis=1),
            )
        if random.random() < 0.5:
            pre, post, mask = (
                np.flip(pre, axis=0),
                np.flip(post, axis=0),
                np.flip(mask, axis=0),
            )
        if random.random() < 0.5:
            turns = random.randint(1, 3)
            pre, post, mask = (
                np.rot90(pre, turns),
                np.rot90(post, turns),
                np.rot90(mask, turns),
            )
    mean = np.asarray(IMAGENET_MEAN, dtype=np.float32).reshape(1, 1, 3)
    std = np.asarray(IMAGENET_STD, dtype=np.float32).reshape(1, 1, 3)
    pre = (pre.astype(np.float32) / 255.0 - mean) / std
    post = (post.astype(np.float32) / 255.0 - mean) / std
    return {
        "pre_image": torch.from_numpy(
            np.ascontiguousarray(pre.transpose(2, 0, 1))
        ).float(),
        "post_image": torch.from_numpy(
            np.ascontiguousarray(post.transpose(2, 0, 1))
        ).float(),
        "building_mask": torch.from_numpy(
            np.ascontiguousarray(mask[None])
        ).float(),
        "label": torch.tensor(CLASS_TO_INDEX[record.damage_class], dtype=torch.long),
    }


def _dataset_records(split: DatasetSplit) -> tuple[list[BuildingRecord], int]:
    records: list[BuildingRecord] = []
    excluded_unclassified = 0
    csv_cache: dict[Path, tuple[bool, list[tuple[str, str, str, Any]]]] = {}
    for item in split.items:
        if item.pre_event_path is None:
            raise TrainingError(
                f"{item.sample_id}: bi-temporal training requires pre_event_path"
            )
        if not item.post_event_path.is_file():
            raise TrainingError(f"post-event image does not exist: {item.post_event_path}")
        if not item.pre_event_path.is_file():
            raise TrainingError(f"pre-event image does not exist: {item.pre_event_path}")
        label_path = Path(item.label_path)
        if label_path.suffix.lower() == ".csv":
            if label_path not in csv_cache:
                csv_cache[label_path] = _read_csv_label_rows(label_path)
            has_image_id, rows = csv_cache[label_path]
            item_records = [
                BuildingRecord(
                    sample_id=item.sample_id,
                    event_id=item.event_id,
                    building_id=building_id,
                    damage_class=damage_class,
                    geometry_spec=geometry_spec,
                    pre_event_path=item.pre_event_path,
                    post_event_path=item.post_event_path,
                )
                for image_id, building_id, damage_class, geometry_spec in rows
                if not has_image_id or image_id == item.sample_id
            ]
            for record in item_records:
                if record.damage_class not in set(TRAIN_CLASSES) | {"un-classified"}:
                    raise TrainingError(
                        f"{record.sample_id}/{record.building_id}: invalid damage class "
                        f"{record.damage_class!r}"
                    )
        else:
            item_records = extract_building_records(item)
        for record in item_records:
            if record.damage_class == "un-classified":
                excluded_unclassified += 1
                continue
            records.append(record)
    if not records:
        raise TrainingError(f"split {split.name!r} contains no four-class buildings")
    return records, excluded_unclassified


class _CropDataset:
    """Torch-compatible dataset that keeps torch imports inside training."""

    def __init__(
        self,
        records: list[BuildingRecord],
        *,
        crop_size: int,
        context_ratio: float,
        augment: bool,
        image_cache_size: int,
    ):
        self.records = records
        self.crop_size = crop_size
        self.context_ratio = context_ratio
        self.augment = augment
        self.image_cache_size = image_cache_size
        self.pre_cache: dict[Path, Any] = {}
        self.post_cache: dict[Path, Any] = {}

    def __len__(self) -> int:
        return len(self.records)

    def __getitem__(self, index: int):
        return _crop_tensor(
            self.records[index],
            crop_size=self.crop_size,
            context_ratio=self.context_ratio,
            augment=self.augment,
            pre_cache=self.pre_cache,
            post_cache=self.post_cache,
        )


def _set_seed(seed: int) -> None:
    random.seed(seed)
    try:
        import numpy as np
        import torch
    except ImportError:
        return
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def _loss_weights(records: list[BuildingRecord], strategy: str):
    import torch

    if strategy != "class_weight":
        return None, None
    counts = Counter(record.damage_class for record in records)
    binary = torch.tensor(
        [
            counts["no-damage"],
            counts["minor-damage"] + counts["major-damage"] + counts["destroyed"],
        ],
        dtype=torch.float64,
    )
    binary = binary / binary.sum()
    binary = torch.rsqrt(binary)
    binary = (binary / binary.mean()).float()
    severity = torch.tensor(
        [
            counts["minor-damage"],
            counts["major-damage"],
            counts["destroyed"],
        ],
        dtype=torch.float64,
    )
    severity = severity.clamp_min(1)
    severity = severity / severity.sum()
    severity = torch.rsqrt(severity)
    severity = (severity / severity.mean()).float()
    return binary, severity


def _compute_loss(
    outputs: Mapping[str, Any],
    labels: Any,
    binary_weights: Any,
    severity_weights: Any,
):
    import torch
    import torch.nn.functional as functional

    damage_target = (labels > 0).long()
    damage_loss = functional.cross_entropy(
        outputs["damage_logits"],
        damage_target,
        weight=binary_weights,
    )
    damaged = labels > 0
    if damaged.any():
        severity_target = labels[damaged] - 1
        severity_loss = functional.cross_entropy(
            outputs["severity_logits"][damaged],
            severity_target,
            weight=severity_weights,
        )
        probabilities = torch.softmax(outputs["severity_logits"][damaged].float(), dim=1)
        ranks = torch.arange(3, device=probabilities.device, dtype=probabilities.dtype)
        ordinal_loss = functional.mse_loss(
            (probabilities * ranks).sum(dim=1),
            severity_target.float(),
        )
    else:
        zero = outputs["severity_logits"].sum() * 0.0
        severity_loss = zero
        ordinal_loss = zero
    total = 0.5 * damage_loss + severity_loss + 0.15 * ordinal_loss
    return total, {
        "damage_loss": float(damage_loss.detach().cpu()),
        "severity_loss": float(severity_loss.detach().cpu()),
        "ordinal_loss": float(ordinal_loss.detach().cpu()),
    }


def _predict_labels(outputs: Mapping[str, Any]):
    import torch

    damaged = outputs["damage_logits"].argmax(dim=1)
    severity = outputs["severity_logits"].argmax(dim=1) + 1
    return torch.where(damaged > 0, severity, torch.zeros_like(severity))


def _macro_f1(targets: list[int], predictions: list[int]) -> dict[str, Any]:
    matrix = [[0 for _ in TRAIN_CLASSES] for _ in TRAIN_CLASSES]
    for target, prediction in zip(targets, predictions):
        matrix[target][prediction] += 1
    support = [sum(row) for row in matrix]
    predicted = [sum(matrix[row][col] for row in range(4)) for col in range(4)]
    per_class: dict[str, dict[str, float | int | None]] = {}
    f1_values: list[float] = []
    for index, name in enumerate(TRAIN_CLASSES):
        tp = matrix[index][index]
        fp = predicted[index] - tp
        fn = support[index] - tp
        denominator = 2 * tp + fp + fn
        f1 = None if denominator == 0 else 2 * tp / denominator
        per_class[name] = {
            "support": support[index],
            "predicted": predicted[index],
            "precision": None if tp + fp == 0 else tp / (tp + fp),
            "recall": None if tp + fn == 0 else tp / (tp + fn),
            "f1": f1,
        }
        if f1 is not None:
            f1_values.append(float(f1))
    complete = all(support[index] > 0 for index in range(4))
    macro = sum(f1_values) / 4 if complete and len(f1_values) == 4 else None
    correct = sum(matrix[index][index] for index in range(4))
    return {
        "accuracy": None if not targets else correct / len(targets),
        "macro_f1_damage4": macro,
        "classes_complete_damage4": complete,
        "per_class": per_class,
        "confusion_matrix": matrix,
    }


def _validate_model(model: Any, loader: Any, device: Any) -> dict[str, Any]:
    import torch

    model.eval()
    targets: list[int] = []
    predictions: list[int] = []
    with torch.inference_mode():
        for batch in loader:
            outputs = model(
                batch["pre_image"].to(device),
                batch["post_image"].to(device),
                batch["building_mask"].to(device),
            )
            predicted = _predict_labels(outputs).cpu().tolist()
            predictions.extend(int(value) for value in predicted)
            targets.extend(int(value) for value in batch["label"].tolist())
    return _macro_f1(targets, predictions)


def _load_classifier_state(model: Any, checkpoint_path: Path | None) -> tuple[dict[str, Any] | None, bool]:
    import torch

    if checkpoint_path is None:
        return None, False
    checkpoint = torch.load(checkpoint_path, map_location="cpu", weights_only=True)
    if not isinstance(checkpoint, Mapping):
        raise TrainingError("base checkpoint must contain a mapping")
    state = checkpoint.get("classifier_state_dict") or checkpoint.get("model_state_dict")
    if not isinstance(state, Mapping):
        raise TrainingError("base checkpoint lacks classifier weights")
    model.load_state_dict(state, strict=True)
    if checkpoint.get("localizer_state_dict") is None:
        return None, False
    return checkpoint, True


def _save_checkpoint(
    path: Path,
    *,
    model: Any,
    epoch: int,
    best_f1: float,
    model_name: str,
    model_version: str,
    strategy: str,
    base_checkpoint: Mapping[str, Any] | None,
) -> None:
    import torch

    payload: dict[str, Any] = {
        "model_name": model_name,
        "model_version": model_version,
        "strategy": strategy,
        "epoch": epoch,
        "best_macro_f1_damage4": best_f1,
        "classifier_model_class": "HierarchicalBuildingDamageClassifier",
        "classifier_state_dict": model.state_dict(),
    }
    if base_checkpoint is not None:
        payload["localizer_model_class"] = base_checkpoint.get(
            "localizer_model_class", "DamageResNetUNetMultiTask"
        )
        payload["localizer_state_dict"] = base_checkpoint["localizer_state_dict"]
    path.parent.mkdir(parents=True, exist_ok=True)
    torch.save(payload, path)


def train_hierarchical_model(
    dataset: DatasetBundle,
    config: TrainingConfig,
    *,
    options: TrainingRunOptions,
) -> tuple[ModelArtifact, dict[str, Any]]:
    """Train one isolated Stage 4 experiment and return its immutable artifact."""

    if options.strategy not in STRATEGIES:
        raise TrainingError(f"unsupported strategy: {options.strategy!r}")
    if config.epochs <= 0 or config.batch_size <= 0 or config.learning_rate <= 0:
        raise TrainingError("epochs, batch_size and learning_rate must be positive")
    if options.crop_size <= 0 or not 0 <= options.context_ratio < 1:
        raise TrainingError("crop_size or context_ratio is invalid")
    try:
        import numpy as np
        import torch
        from torch.utils.data import DataLoader, WeightedRandomSampler
    except ImportError as exc:
        raise TrainingError(
            "PyTorch is required for training; install torch and torchvision first"
        ) from exc
    from .models.building_damage_hierarchical import (
        HierarchicalBuildingDamageClassifier,
    )

    if "train" not in dataset.splits or "val" not in dataset.splits:
        raise TrainingError("dataset must contain frozen train and val splits")
    train_records, train_excluded = _dataset_records(dataset.splits["train"])
    val_records, val_excluded = _dataset_records(dataset.splits["val"])
    _set_seed(config.seed)

    if config.device == "auto":
        device_name = "cuda" if torch.cuda.is_available() else "cpu"
    else:
        device_name = config.device
    if device_name.startswith("cuda") and not torch.cuda.is_available():
        raise TrainingError("config.device requests CUDA but CUDA is unavailable")
    device = torch.device(device_name)

    base_checkpoint_path = options.base_checkpoint
    if base_checkpoint_path is None:
        env_checkpoint = os.environ.get("REMOTE_IMAGE_C2_BASE_CHECKPOINT")
        if env_checkpoint:
            base_checkpoint_path = Path(env_checkpoint)
    if base_checkpoint_path is not None and not base_checkpoint_path.is_file():
        raise TrainingError(f"base checkpoint does not exist: {base_checkpoint_path}")

    model = HierarchicalBuildingDamageClassifier(
        pretrained=(base_checkpoint_path is None and options.pretrained_without_base),
        dropout=0.2,
    ).to(device)
    base_payload, has_localizer = _load_classifier_state(model, base_checkpoint_path)
    if options.base_checkpoint is not None and not has_localizer:
        # A classifier-only warm start is useful for local experiments, but the
        # caller must not describe it as a runnable combined package.
        base_payload = None

    train_data = _CropDataset(
        train_records,
        crop_size=options.crop_size,
        context_ratio=options.context_ratio,
        augment=True,
        image_cache_size=options.image_cache_size,
    )
    val_data = _CropDataset(
        val_records,
        crop_size=options.crop_size,
        context_ratio=options.context_ratio,
        augment=False,
        image_cache_size=options.image_cache_size,
    )
    sampler = None
    if options.strategy == "balanced_sampling":
        counts = Counter(
            (record.event_id, record.damage_class) for record in train_records
        )
        weights = [1.0 / counts[(record.event_id, record.damage_class)] for record in train_records]
        sampler = WeightedRandomSampler(
            weights=torch.tensor(weights, dtype=torch.double),
            num_samples=len(train_records),
            replacement=True,
        )
    workers = 0 if os.name == "nt" else 2
    train_loader = DataLoader(
        train_data,
        batch_size=config.batch_size,
        shuffle=sampler is None,
        sampler=sampler,
        num_workers=workers,
    )
    val_loader = DataLoader(
        val_data,
        batch_size=config.batch_size,
        shuffle=False,
        num_workers=workers,
    )
    binary_weights, severity_weights = _loss_weights(
        train_records, options.strategy
    )
    if binary_weights is not None:
        binary_weights = binary_weights.to(device)
        severity_weights = severity_weights.to(device)

    encoder_parameters = list(model.encoder.parameters())
    encoder_ids = {id(parameter) for parameter in encoder_parameters}
    head_parameters = [
        parameter
        for parameter in model.parameters()
        if id(parameter) not in encoder_ids
    ]
    optimizer = torch.optim.AdamW(
        [
            {"params": encoder_parameters, "lr": config.learning_rate * 0.25},
            {"params": head_parameters, "lr": config.learning_rate},
        ],
        weight_decay=1e-4,
    )
    scaler = torch.cuda.amp.GradScaler(
        enabled=options.amp and device.type == "cuda"
    )
    output_dir = Path(options.output_dir).resolve()
    if output_dir.exists() and any(output_dir.iterdir()):
        raise TrainingError(f"training output directory must be new or empty: {output_dir}")
    output_dir.mkdir(parents=True, exist_ok=True)

    model_name = options.model_name
    model_version = options.model_version or (
        f"{options.strategy}-seed{config.seed}-epochs{config.epochs}"
    )
    best_f1 = -math.inf
    best_epoch = 0
    history: list[dict[str, Any]] = []
    global_step = 0
    total_steps = config.epochs * len(train_loader)
    if options.max_steps is not None:
        total_steps = min(total_steps, options.max_steps)
    for epoch in range(1, config.epochs + 1):
        model.train()
        running_loss = 0.0
        steps = 0
        for batch in train_loader:
            if global_step >= total_steps:
                break
            pre = batch["pre_image"].to(device)
            post = batch["post_image"].to(device)
            mask = batch["building_mask"].to(device)
            labels = batch["label"].to(device)
            optimizer.zero_grad(set_to_none=True)
            if scaler.is_enabled():
                with torch.autocast(device_type="cuda", dtype=torch.float16):
                    outputs = model(pre, post, mask)
                    loss, _ = _compute_loss(
                        outputs, labels, binary_weights, severity_weights
                    )
                if not torch.isfinite(loss).item():
                    raise TrainingError(f"non-finite loss at step {global_step + 1}")
                scaler.scale(loss).backward()
                scaler.unscale_(optimizer)
                torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                scaler.step(optimizer)
                scaler.update()
            else:
                outputs = model(pre, post, mask)
                loss, _ = _compute_loss(
                    outputs, labels, binary_weights, severity_weights
                )
                if not torch.isfinite(loss).item():
                    raise TrainingError(f"non-finite loss at step {global_step + 1}")
                loss.backward()
                torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                optimizer.step()
            running_loss += float(loss.detach().cpu())
            steps += 1
            global_step += 1
            if global_step >= total_steps:
                break
        metrics = _validate_model(model, val_loader, device)
        current_f1 = (
            float(metrics["macro_f1_damage4"])
            if metrics["macro_f1_damage4"] is not None
            else -math.inf
        )
        row = {
            "epoch": epoch,
            "global_step": global_step,
            "train_loss": running_loss / max(steps, 1),
            "validation": metrics,
        }
        history.append(row)
        if current_f1 > best_f1:
            best_f1 = current_f1
            best_epoch = epoch
            _save_checkpoint(
                output_dir / "best_model.pt",
                model=model,
                epoch=epoch,
                best_f1=current_f1,
                model_name=model_name,
                model_version=model_version,
                strategy=options.strategy,
                base_checkpoint=base_payload,
            )
        if global_step >= total_steps:
            break

    if best_epoch == 0:
        # Save the last epoch even when validation has no complete four-class split.
        _save_checkpoint(
            output_dir / "best_model.pt",
            model=model,
            epoch=epoch,
            best_f1=current_f1 if current_f1 != -math.inf else 0.0,
            model_name=model_name,
            model_version=model_version,
            strategy=options.strategy,
            base_checkpoint=base_payload,
        )
    weights_path = output_dir / "best_model.pt"
    dataset_manifest_path = output_dir / "dataset_manifest.json"
    dataset_manifest_path.write_text(
        json.dumps(to_payload(dataset.manifest), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    report = {
        "schema_version": "stage4-training-report-1.0",
        "status": "provisional",
        "model_name": model_name,
        "model_version": model_version,
        "strategy": options.strategy,
        "seed": config.seed,
        "device": str(device),
        "train_buildings": len(train_records),
        "validation_buildings": len(val_records),
        "excluded_unclassified": {
            "train": train_excluded,
            "validation": val_excluded,
        },
        "best_epoch": best_epoch or epoch,
        "best_macro_f1_damage4": best_f1 if best_f1 != -math.inf else None,
        "has_preserved_localizer": base_payload is not None,
        "history": history,
        "warnings": (
            [
                "Training does not establish a signable test result; evaluate on the frozen test split separately.",
                "The current public split is provisional until R2 freezes the independent reference labels.",
            ]
        ),
    }
    (output_dir / "training_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        )
    artifact = ModelArtifact(
        model_name=model_name,
        model_version=model_version,
        task="building_damage",
        weights_path=weights_path,
        weights_sha256=_sha256_file(weights_path),
        training_config=config,
        dataset_manifest_path=dataset_manifest_path,
        trained_at=datetime.now(timezone.utc),
    )
    return artifact, report


def train_model(dataset: DatasetBundle, config: TrainingConfig) -> ModelArtifact:
    """Public C2-02 entry using environment-selected strategy/output."""

    strategy = os.environ.get("REMOTE_IMAGE_C2_TRAIN_STRATEGY", "baseline")
    configured_output = os.environ.get("REMOTE_IMAGE_C2_TRAIN_OUTPUT")
    if configured_output:
        output_dir = Path(configured_output)
    else:
        output_dir = (
            _project_root()
            / "outputs"
            / "c2_training"
            / f"{strategy}-seed{config.seed}-epochs{config.epochs}"
        )
    base_value = os.environ.get("REMOTE_IMAGE_C2_BASE_CHECKPOINT")
    options = TrainingRunOptions(
        strategy=strategy,
        output_dir=output_dir,
        base_checkpoint=Path(base_value) if base_value else None,
    )
    artifact, _ = train_hierarchical_model(dataset, config, options=options)
    return artifact
