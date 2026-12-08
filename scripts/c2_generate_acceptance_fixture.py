#!/usr/bin/env python3
"""Generate the small georeferenced C2 acceptance input fixture."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import tifffile


EVENT_ID = "c2-acceptance-synthetic"
STUDY_AREA_ID = "c2-acceptance-area"
EPSG = 4326
ORIGIN_X = 116.0
ORIGIN_Y = 39.901
PIXEL_SIZE_X = 0.00000585
PIXEL_SIZE_Y = 0.00000452
WIDTH = 160
HEIGHT = 160

BUILDINGS = (
    (
        "C2-BLD-001",
        (
            (116.00010, 39.90080),
            (116.00020, 39.90080),
            (116.00020, 39.90090),
            (116.00010, 39.90090),
            (116.00010, 39.90080),
        ),
    ),
    (
        "C2-BLD-002",
        (
            (116.00030, 39.90070),
            (116.00040, 39.90070),
            (116.00040, 39.90080),
            (116.00030, 39.90080),
            (116.00030, 39.90070),
        ),
    ),
)


def _geo_tags() -> tuple[tuple[tuple[int, int, int, object], ...]]:
    return (
        (
            (33550, 12, 3, (PIXEL_SIZE_X, PIXEL_SIZE_Y, 0.0)),
            (
                33922,
                12,
                6,
                (0.0, 0.0, 0.0, ORIGIN_X, ORIGIN_Y, 0.0),
            ),
            (
                34735,
                3,
                24,
                (
                    1,
                    1,
                    0,
                    5,
                    1024,
                    0,
                    1,
                    1,
                    1025,
                    0,
                    1,
                    1,
                    2048,
                    0,
                    1,
                    EPSG,
                    2054,
                    0,
                    1,
                    9102,
                    2057,
                    0,
                    1,
                    9001,
                ),
            ),
        )
    )


def _write_tiff(path: Path, image: np.ndarray) -> None:
    tifffile.imwrite(
        path,
        image,
        photometric="rgb",
        extratags=_geo_tags(),
    )


def _pixel_rect(
    image: np.ndarray,
    min_x: float,
    min_y: float,
    max_x: float,
    max_y: float,
    color: tuple[int, int, int],
) -> None:
    column_min = int((min_x - ORIGIN_X) / PIXEL_SIZE_X)
    column_max = int((max_x - ORIGIN_X) / PIXEL_SIZE_X)
    row_min = int((ORIGIN_Y - max_y) / PIXEL_SIZE_Y)
    row_max = int((ORIGIN_Y - min_y) / PIXEL_SIZE_Y)
    image[row_min:row_max, column_min:column_max] = color


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("tests/fixtures/c2_acceptance"),
    )
    args = parser.parse_args()
    output = args.output_dir
    output.mkdir(parents=True, exist_ok=True)

    x = np.linspace(0, 1, WIDTH, dtype=np.float32)
    y = np.linspace(0, 1, HEIGHT, dtype=np.float32)
    xx, yy = np.meshgrid(x, y)
    pre = np.empty((HEIGHT, WIDTH, 3), dtype=np.uint8)
    pre[..., 0] = np.clip(45 + 35 * xx, 0, 255).astype(np.uint8)
    pre[..., 1] = np.clip(85 + 45 * yy, 0, 255).astype(np.uint8)
    pre[..., 2] = np.clip(55 + 25 * (xx + yy) / 2, 0, 255).astype(np.uint8)
    post = pre.copy()

    for building_id, coordinates in BUILDINGS:
        xs = [point[0] for point in coordinates]
        ys = [point[1] for point in coordinates]
        _pixel_rect(
            pre,
            min(xs),
            min(ys),
            max(xs),
            max(ys),
            (185, 185, 175),
        )
        post_color = (185, 185, 175)
        if building_id == "C2-BLD-002":
            post_color = (95, 85, 75)
        _pixel_rect(
            post,
            min(xs),
            min(ys),
            max(xs),
            max(ys),
            post_color,
        )

    _write_tiff(output / "pre_event.tif", pre)
    _write_tiff(output / "post_event.tif", post)

    buildings = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {
                    "building_id": building_id,
                    "fixture_only": True,
                },
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [list(coordinates)],
                },
            }
            for building_id, coordinates in BUILDINGS
        ],
    }
    (output / "buildings.geojson").write_text(
        json.dumps(buildings, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    study_area = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"study_area_id": STUDY_AREA_ID},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            (ORIGIN_X, ORIGIN_Y - HEIGHT * PIXEL_SIZE_Y),
                            (
                                ORIGIN_X + WIDTH * PIXEL_SIZE_X,
                                ORIGIN_Y - HEIGHT * PIXEL_SIZE_Y,
                            ),
                            (ORIGIN_X + WIDTH * PIXEL_SIZE_X, ORIGIN_Y),
                            (ORIGIN_X, ORIGIN_Y),
                            (ORIGIN_X, ORIGIN_Y - HEIGHT * PIXEL_SIZE_Y),
                        ]
                    ],
                },
            }
        ],
    }
    (output / "study_area.geojson").write_text(
        json.dumps(study_area, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    request = {
        "schema_version": "2.0",
        "event_id": EVENT_ID,
        "study_area": {
            "identifier": STUDY_AREA_ID,
            "boundary": "tests/fixtures/c2_acceptance/study_area.geojson",
            "coordinate_reference_system": f"EPSG:{EPSG}",
        },
        "post_event": {
            "asset_id": "c2-post",
            "path": "tests/fixtures/c2_acceptance/post_event.tif",
            "acquired_at": None,
            "source": "synthetic_fixture",
            "coordinate_reference_system": f"EPSG:{EPSG}",
            "pixel_size_m": 0.5,
            "bands": ["R", "G", "B"],
            "footprint": None,
            "source_type": "satellite",
            "is_substitute": False,
            "quality_notes": "Synthetic georeferenced fixture; not a scientific result.",
        },
        "model_name": "damage-two-stage-hierarchical-r50",
        "model_version": "v1",
        "pre_event": {
            "asset_id": "c2-pre",
            "path": "tests/fixtures/c2_acceptance/pre_event.tif",
            "acquired_at": None,
            "source": "synthetic_fixture",
            "coordinate_reference_system": f"EPSG:{EPSG}",
            "pixel_size_m": 0.5,
            "bands": ["R", "G", "B"],
            "footprint": None,
            "source_type": "satellite",
            "is_substitute": False,
            "quality_notes": "Synthetic georeferenced fixture; not a scientific result.",
        },
        "building_footprints": "tests/fixtures/c2_acceptance/buildings.geojson",
        "task": "building_damage",
    }
    (output / "request.json").write_text(
        json.dumps(request, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
