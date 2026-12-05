"""Tile planning and overlap-aware probability fusion."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np

from .manifest import ManifestError


@dataclass(frozen=True)
class TileBox:
    tile_id: str
    row: int
    col: int
    x: int
    y: int
    width: int
    height: int
    is_edge_tile: bool

    @property
    def bounds(self) -> tuple[int, int, int, int]:
        return self.x, self.y, self.x + self.width, self.y + self.height


def _axis_starts(length: int, tile_size: int, stride: int) -> list[int]:
    if length < tile_size:
        raise ManifestError(
            f"image axis length {length} is smaller than tile size {tile_size}"
        )
    starts = list(range(0, length - tile_size + 1, stride))
    final_start = length - tile_size
    if starts[-1] != final_start:
        starts.append(final_start)
    return starts


def plan_tiles(
    width: int,
    height: int,
    tile_size_px: int,
    overlap_ratio: float,
) -> list[TileBox]:
    if width <= 0 or height <= 0:
        raise ManifestError("image width and height must be positive")
    if tile_size_px <= 0:
        raise ManifestError("tile_size_px must be positive")
    if not 0 <= overlap_ratio < 1:
        raise ManifestError("overlap_ratio must be in [0,1)")
    stride = max(1, int(round(tile_size_px * (1.0 - overlap_ratio))))
    x_starts = _axis_starts(width, tile_size_px, stride)
    y_starts = _axis_starts(height, tile_size_px, stride)
    tiles: list[TileBox] = []
    for row, y in enumerate(y_starts):
        for col, x in enumerate(x_starts):
            tiles.append(
                TileBox(
                    tile_id=f"tile_r{row}_c{col}",
                    row=row,
                    col=col,
                    x=x,
                    y=y,
                    width=tile_size_px,
                    height=tile_size_px,
                    is_edge_tile=(
                        x == 0
                        or y == 0
                        or x + tile_size_px == width
                        or y + tile_size_px == height
                    ),
                )
            )
    return tiles


def merge_probability_tiles(
    output_shape: tuple[int, int, int],
    tiles: Sequence[TileBox],
    tile_probabilities: Sequence[np.ndarray],
    tile_valid_masks: Sequence[np.ndarray] | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    if len(tiles) != len(tile_probabilities):
        raise ManifestError("tiles and tile_probabilities must have equal length")
    height, width, class_count = output_shape
    sums = np.zeros((height, width, class_count), dtype=np.float64)
    weights = np.zeros((height, width), dtype=np.float64)
    for index, (tile, probabilities) in enumerate(zip(tiles, tile_probabilities)):
        expected = (tile.height, tile.width, class_count)
        if probabilities.shape != expected:
            raise ManifestError(
                f"tile {index} probability shape {probabilities.shape} != {expected}"
            )
        if tile_valid_masks is None:
            valid = np.ones((tile.height, tile.width), dtype=bool)
        else:
            valid = np.asarray(tile_valid_masks[index], dtype=bool)
            if valid.shape != (tile.height, tile.width):
                raise ManifestError(
                    f"tile {index} valid mask shape {valid.shape} "
                    f"!= {(tile.height, tile.width)}"
                )
        y0, y1 = tile.y, tile.y + tile.height
        x0, x1 = tile.x, tile.x + tile.width
        sums[y0:y1, x0:x1] += probabilities * valid[..., None]
        weights[y0:y1, x0:x1] += valid
    fused = np.zeros_like(sums, dtype=np.float32)
    covered = weights > 0
    fused[covered] = sums[covered] / weights[covered, None]
    return fused, covered


def softmax(logits: np.ndarray, axis: int = -1) -> np.ndarray:
    values = np.asarray(logits, dtype=np.float64)
    shifted = values - np.max(values, axis=axis, keepdims=True)
    exp_values = np.exp(shifted)
    return (exp_values / np.sum(exp_values, axis=axis, keepdims=True)).astype(
        np.float32
    )
