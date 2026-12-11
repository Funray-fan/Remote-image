"""生成阶段三 R1 的小型合成正射样例（synthetic，仅验证流程）。

正射样例使用 EPSG:32650、0.1 m 像元、RGB uint8，并留出一条 NoData 带，
用于检查裁切、CRS 转换、有效范围矢量和“不覆盖输入”。研究区文件使用
EPSG:4326，模拟真实交接中研究区与正射 CRS 不同的情况。

用法：
    python scripts/generate_stage3_ortho_fixture.py [--output-dir tests/fixtures/stage3_synthetic]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import rasterio
from pyproj import Transformer
from rasterio.transform import from_origin
from shapely.geometry import Polygon, mapping

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "tests" / "fixtures" / "stage3_synthetic"

ORIGIN_X = 500000.0
ORIGIN_Y = 4400000.0
PIXEL = 0.1
WIDTH = 400
HEIGHT = 300
CRS = "EPSG:32650"

# 研究区在正射内部留出边距：裁切应真的收缩范围，而不是整幅拷贝。
AREA_LOCAL_BOX = (500008.0, 4399978.0, 500032.0, 4399992.0)


def _write_geojson(path: Path, polygon: Polygon, source_crs: str, name: str) -> None:
    transformer = Transformer.from_crs(source_crs, "EPSG:4326", always_xy=True)
    lonlat = Polygon([transformer.transform(x, y) for x, y in polygon.exterior.coords])
    payload = {
        "type": "FeatureCollection",
        "name": name,
        "features": [
            {
                "type": "Feature",
                "properties": {"name": name, "synthetic": True},
                "geometry": mapping(lonlat),
            }
        ],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def build(output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    transform = from_origin(ORIGIN_X, ORIGIN_Y, PIXEL, PIXEL)

    red = np.arange(WIDTH * HEIGHT, dtype=np.uint16).reshape(HEIGHT, WIDTH) % 251
    green = (red // 3).astype(np.uint8)
    blue = (255 - red % 255).astype(np.uint8)
    red = (red % 251).astype(np.uint8)
    bands = np.stack([red, green, blue])

    # 一条 20 像元的 NoData 带（0.1 m 像元即 2 m 宽），验证有效范围而不是整幅。
    bands[:, 120:140, :] = 0

    ortho = output_dir / "ortho_source.tif"
    with rasterio.open(
        ortho, "w", driver="GTiff", width=WIDTH, height=HEIGHT, count=3, dtype="uint8",
        crs=CRS, transform=transform, nodata=0, compress="deflate",
    ) as dataset:
        dataset.write(bands)
        dataset.set_band_description(1, "R")
        dataset.set_band_description(2, "G")
        dataset.set_band_description(3, "B")
        dataset.update_tags(
            synthetic="true",
            purpose="stage3 R1 clip/registration fixture; not a real disaster orthomosaic",
            pixel_size_m=str(PIXEL),
        )

    area = Polygon(
        [
            (AREA_LOCAL_BOX[0], AREA_LOCAL_BOX[1]),
            (AREA_LOCAL_BOX[2], AREA_LOCAL_BOX[1]),
            (AREA_LOCAL_BOX[2], AREA_LOCAL_BOX[3]),
            (AREA_LOCAL_BOX[0], AREA_LOCAL_BOX[3]),
        ]
    )
    _write_geojson(output_dir / "study_area.geojson", area, CRS, "stage3_synthetic_area")

    far_away = Polygon(
        [
            (AREA_LOCAL_BOX[0] + 5000, AREA_LOCAL_BOX[1] + 5000),
            (AREA_LOCAL_BOX[2] + 5000, AREA_LOCAL_BOX[1] + 5000),
            (AREA_LOCAL_BOX[2] + 5000, AREA_LOCAL_BOX[3] + 5000),
            (AREA_LOCAL_BOX[0] + 5000, AREA_LOCAL_BOX[3] + 5000),
        ]
    )
    _write_geojson(output_dir / "study_area_outside.geojson", far_away, CRS, "stage3_area_outside")

    no_crs = output_dir / "ortho_no_crs.tif"
    with rasterio.open(
        no_crs, "w", driver="GTiff", width=32, height=24, count=1, dtype="uint8",
        transform=from_origin(0, 0, 1, 1), compress="deflate",
    ) as dataset:
        dataset.write(np.zeros((1, 24, 32), dtype="uint8"))

    (output_dir / "README.md").write_text(
        "# 阶段三 R1 合成正射样例\n\n"
        "本目录数据由 `scripts/generate_stage3_ortho_fixture.py` 生成，**不是真实灾区正射**，\n"
        "只用于验证 R1 的正射登记、裁切、CRS 转换、有效范围与错误路径。\n\n"
        "| 文件 | 用途 |\n|---|---|\n"
        "| `ortho_source.tif` | EPSG:32650、0.1 m、RGB uint8、含 NoData 带的合成正射 |\n"
        "| `study_area.geojson` | EPSG:4326 研究区，位于正射内部并留边距 |\n"
        "| `study_area_outside.geojson` | 与正射不重叠的研究区，用于错误路径 |\n"
        "| `ortho_no_crs.tif` | 无 CRS 的栅格，登记必须被拒绝 |\n\n"
        "登记时须声明 `source_type=uav_orthomosaic` 且 `is_substitute=true`，\n"
        "不得据此宣称真实灾区精度。\n",
        encoding="utf-8",
    )
    print(f"wrote stage3 R1 synthetic fixtures to {output_dir.as_posix()}")


def main() -> None:
    parser = argparse.ArgumentParser(description="生成阶段三 R1 合成正射样例")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    build(args.output_dir)


if __name__ == "__main__":
    main()
