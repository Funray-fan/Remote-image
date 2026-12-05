"""C2 sliding-window prediction and stage-two artifact writing."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

import numpy as np

from .building_aggregation import aggregate_probabilities_for_footprints
from .manifest import (
    DAMAGE_CLASSES,
    InferenceOptions,
    ManifestError,
    ordered_class_names,
)
from .tiling import TileBox, merge_probability_tiles, plan_tiles, softmax


class InferenceError(ValueError):
    """Raised when the model adapter or inference inputs are invalid."""


ModelForward = Callable[
    [np.ndarray | None, np.ndarray, np.ndarray],
    Any,
]


def _as_numpy(value: Any) -> np.ndarray:
    if hasattr(value, "detach"):
        value = value.detach()
    if hasattr(value, "cpu"):
        value = value.cpu()
    if hasattr(value, "numpy"):
        value = value.numpy()
    return np.asarray(value)


def run_sliding_window_prediction(
    *,
    pre_image: np.ndarray | None,
    post_image: np.ndarray,
    valid_mask: np.ndarray | None,
    model_forward: ModelForward,
    options: InferenceOptions,
    output_is_logits: bool = True,
    class_count: int = len(DAMAGE_CLASSES),
) -> tuple[np.ndarray, np.ndarray, list[TileBox]]:
    post = np.asarray(post_image)
    if post.ndim != 3:
        raise InferenceError("post_image must be HxWxC")
    if valid_mask is None:
        valid = np.ones(post.shape[:2], dtype=bool)
    else:
        valid = np.asarray(valid_mask, dtype=bool)
        if valid.shape != post.shape[:2]:
            raise InferenceError("valid_mask must match post_image spatial shape")
    pre = None
    if pre_image is not None:
        pre = np.asarray(pre_image)
        if pre.shape != post.shape:
            raise InferenceError("pre_image and post_image shapes differ")
    if options.tile_size_px is None or options.overlap_ratio is None:
        raise InferenceError("tile_size_px and overlap_ratio must be resolved")
    if options.batch_size is None:
        raise InferenceError("batch_size must be resolved")

    height, width = post.shape[:2]
    tiles = plan_tiles(
        width,
        height,
        tile_size_px=options.tile_size_px,
        overlap_ratio=options.overlap_ratio,
    )
    tile_probabilities: list[np.ndarray] = []
    tile_valid_masks: list[np.ndarray] = []
    for start in range(0, len(tiles), options.batch_size):
        batch_tiles = tiles[start : start + options.batch_size]
        post_batch = np.stack(
            [
                post[
                    tile.y : tile.y + tile.height,
                    tile.x : tile.x + tile.width,
                    :,
                ]
                for tile in batch_tiles
            ],
            axis=0,
        )
        pre_batch = (
            None
            if pre is None
            else np.stack(
                [
                    pre[
                        tile.y : tile.y + tile.height,
                        tile.x : tile.x + tile.width,
                        :,
                    ]
                    for tile in batch_tiles
                ],
                axis=0,
            )
        )
        valid_batch = np.stack(
            [
                valid[
                    tile.y : tile.y + tile.height,
                    tile.x : tile.x + tile.width,
                ]
                for tile in batch_tiles
            ],
            axis=0,
        )
        output = _as_numpy(model_forward(pre_batch, post_batch, valid_batch))
        expected = (
            len(batch_tiles),
            options.tile_size_px,
            options.tile_size_px,
            class_count,
        )
        if output.shape != expected:
            raise InferenceError(
                f"model output shape {output.shape} does not match expected {expected}"
            )
        probabilities = softmax(output) if output_is_logits else output.astype(np.float32)
        if np.any(~np.isfinite(probabilities)):
            raise InferenceError("model output contains NaN or Inf")
        if np.any(probabilities < 0):
            raise InferenceError("model probabilities contain negative values")
        sums = probabilities.sum(axis=-1)
        if output_is_logits and not np.allclose(sums, 1.0, atol=1e-4):
            raise InferenceError("softmax probabilities do not sum to one")
        for index, tile in enumerate(batch_tiles):
            tile_probabilities.append(probabilities[index])
            tile_valid_masks.append(valid_batch[index])

    fused, covered = merge_probability_tiles(
        (height, width, class_count),
        tiles,
        tile_probabilities,
        tile_valid_masks,
    )
    return fused, covered, tiles


def _write_tile_index(
    tiles: Sequence[TileBox],
    covered: np.ndarray,
    *,
    transform: object,
    raster_crs: str,
    source_asset_id: str,
    output_path: Path,
) -> None:
    import geopandas as gpd
    from shapely.geometry import box

    records = []
    geometry = []
    for tile in tiles:
        left, top = transform * (tile.x, tile.y)
        right, bottom = transform * (tile.x + tile.width, tile.y + tile.height)
        local_valid = covered[
            tile.y : tile.y + tile.height,
            tile.x : tile.x + tile.width,
        ]
        records.append(
            {
                "tile_id": tile.tile_id,
                "source_asset_id": source_asset_id,
                "row": tile.row,
                "col": tile.col,
                "valid_fraction": float(local_valid.mean()),
                "is_edge_tile": tile.is_edge_tile,
            }
        )
        geometry.append(box(left, bottom, right, top))
    if not tiles:
        raise InferenceError("cannot write an empty tile index")
    gdf = gpd.GeoDataFrame(records, geometry=geometry, crs=raster_crs)
    gdf.to_file(output_path, layer="tile_index", driver="GPKG")


def _write_damage_mask(
    probabilities: np.ndarray,
    covered: np.ndarray,
    *,
    transform: object,
    raster_crs: str,
    class_map: dict[str, int],
    output_path: Path,
) -> None:
    import rasterio

    classes = np.argmax(probabilities, axis=-1).astype(np.uint8)
    classes[~covered] = 255
    height, width = classes.shape
    with rasterio.open(
        output_path,
        "w",
        driver="GTiff",
        height=height,
        width=width,
        count=1,
        dtype="uint8",
        crs=raster_crs,
        transform=transform,
        nodata=255,
        compress="deflate",
    ) as dataset:
        dataset.write(classes, 1)
        description = "damage_class_map:" + ",".join(
            f"{index}={class_name}"
            for class_name, index in sorted(class_map.items(), key=lambda item: item[1])
        )
        dataset.set_band_description(1, description)


def predict_and_write(
    *,
    pre_image: np.ndarray | None,
    post_image: np.ndarray,
    valid_mask: np.ndarray | None,
    transform: object,
    raster_crs: str,
    buildings: object,
    model_forward: ModelForward,
    options: InferenceOptions,
    output_dir: Path,
    event_id: str,
    study_area_id: str,
    source_asset_id: str,
    source: str,
    model_name: str,
    model_version: str,
    class_map: dict[str, int] | None = None,
    building_id_field: str = "building_id",
    output_is_logits: bool = True,
    all_touched: bool = False,
) -> dict[str, Any]:
    class_map = class_map or {
        name: index for index, name in enumerate(DAMAGE_CLASSES)
    }
    class_names = ordered_class_names(class_map)
    if options.confidence_threshold is None:
        raise InferenceError("confidence_threshold must be resolved")
    if options.device is None:
        raise InferenceError("device must be resolved")

    output_dir.mkdir(parents=True, exist_ok=True)
    probabilities, covered, tiles = run_sliding_window_prediction(
        pre_image=pre_image,
        post_image=post_image,
        valid_mask=valid_mask,
        model_forward=model_forward,
        options=options,
        output_is_logits=output_is_logits,
    )
    damage_vector = aggregate_probabilities_for_footprints(
        probabilities,
        covered,
        transform,
        buildings,
        raster_crs=raster_crs,
        class_names=class_names,
        confidence_threshold=options.confidence_threshold,
        event_id=event_id,
        source=source,
        model_name=model_name,
        model_version=model_version,
        building_id_field=building_id_field,
        all_touched=all_touched,
    )

    damage_vector_path = output_dir / "damage_vector.gpkg"
    tile_index_path = output_dir / "tile_index.gpkg"
    damage_mask_path = output_dir / "damage_mask.tif"
    metadata_path = output_dir / "metadata.json"
    damage_vector.to_file(damage_vector_path, layer="damage_vector", driver="GPKG")
    _write_tile_index(
        tiles,
        covered,
        transform=transform,
        raster_crs=raster_crs,
        source_asset_id=source_asset_id,
        output_path=tile_index_path,
    )
    _write_damage_mask(
        probabilities,
        covered,
        transform=transform,
        raster_crs=raster_crs,
        class_map=class_map,
        output_path=damage_mask_path,
    )
    metadata = {
        "schema_version": "1.0",
        "event_id": event_id,
        "study_area_id": study_area_id,
        "source_asset_id": source_asset_id,
        "input_asset_ids": [source_asset_id],
        "source": source,
        "method": "building_damage_inference",
        "method_version": model_version,
        "model_name": model_name,
        "model_version": model_version,
        "parameters": options.to_dict(),
        "class_map": class_map,
        "confidence_threshold": options.confidence_threshold,
        "tile_count": len(tiles),
        "building_count": len(damage_vector),
        "unclassified_count": int(
            (damage_vector["damage_class"] == "un-classified").sum()
        ),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "warnings": [],
    }
    metadata_path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return {
        "artifacts": {
            "damage_vector": str(damage_vector_path),
            "tile_index": str(tile_index_path),
            "damage_mask": str(damage_mask_path),
            "metadata": str(metadata_path),
        },
        "model_name": model_name,
        "model_version": model_version,
        "meta": metadata,
    }
