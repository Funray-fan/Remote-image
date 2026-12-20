#!/usr/bin/env python3
"""Run the trained C2 model and write v2 Stage 2 artifacts."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from remote_image.core.contracts import (  # noqa: E402
    DamageRequest,
    InferenceOptions,
    RasterAsset,
    StudyArea,
)
from remote_image.core.damage_validation import (  # noqa: E402
    validate_damage_output,
    validate_request_for_manifest,
)
from remote_image.core.model_manifest import (  # noqa: E402
    load_model_manifest,
    merge_inference_options,
)
from remote_image.core.serialization import to_payload  # noqa: E402
from remote_image.modules.damage.final_adapter import (  # noqa: E402
    HierarchicalDamageAdapter,
)


def _raster_asset(asset_id: str, path: Path, source: str) -> RasterAsset:
    try:
        import rasterio
    except ImportError as exc:  # pragma: no cover
        raise SystemExit("rasterio is required for C2 inference") from exc
    with rasterio.open(path) as dataset:
        if dataset.crs is None:
            raise SystemExit(f"{path}: raster has no CRS")
        if dataset.crs.is_projected:
            pixel_size = abs(float(dataset.transform.a))
        else:
            center_latitude = (
                dataset.transform.f
                + dataset.transform.e * dataset.height / 2.0
            )
            pixel_size = max(
                abs(float(dataset.transform.a))
                * 111_320.0
                * math.cos(math.radians(center_latitude)),
                abs(float(dataset.transform.e)) * 110_540.0,
            )
        return RasterAsset(
            asset_id=asset_id,
            path=path,
            acquired_at=None,
            source=source,
            coordinate_reference_system=dataset.crs.to_string(),
            pixel_size_m=pixel_size,
            bands=("R", "G", "B"),
            footprint=None,
            source_type="satellite",
            is_substitute=False,
            quality_notes=None,
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--pre", type=Path, required=True)
    parser.add_argument("--post", type=Path, required=True)
    parser.add_argument("--footprints", type=Path, required=True)
    parser.add_argument("--study-boundary", type=Path, required=True)
    parser.add_argument("--event-id", required=True)
    parser.add_argument("--study-area-id", required=True)
    parser.add_argument("--output-root", type=Path, default=Path("outputs"))
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--batch-size", type=int, default=2)
    parser.add_argument("--confidence-threshold", type=float, default=0.3)
    parser.add_argument("--crop-size", type=int, default=160)
    args = parser.parse_args()

    pre_path = args.pre.resolve()
    post_path = args.post.resolve()
    footprints = args.footprints.resolve()
    boundary = args.study_boundary.resolve()
    for path in (pre_path, post_path, footprints, boundary):
        if not path.is_file():
            raise SystemExit(f"missing input: {path}")

    manifest = load_model_manifest(
        args.manifest,
        project_root=PROJECT_ROOT,
    )
    post_event = _raster_asset("post_event", post_path, "satellite")
    pre_event = _raster_asset("pre_event", pre_path, "satellite")
    if pre_event.coordinate_reference_system != post_event.coordinate_reference_system:
        raise SystemExit("pre/post raster CRS mismatch")
    study_area = StudyArea(
        identifier=args.study_area_id,
        boundary=str(boundary),
        coordinate_reference_system=post_event.coordinate_reference_system,
    )
    request = DamageRequest(
        event_id=args.event_id,
        study_area=study_area,
        pre_event=pre_event,
        post_event=post_event,
        building_footprints=footprints,
        model_name=manifest.model_name,
        model_version=manifest.model_version,
        task=manifest.task,
    )
    validate_request_for_manifest(request, manifest)
    options = merge_inference_options(
        manifest,
        InferenceOptions(
            device=args.device,
            batch_size=args.batch_size,
            confidence_threshold=args.confidence_threshold,
        ),
    )
    adapter = HierarchicalDamageAdapter.from_manifest(
        manifest,
        device=args.device,
        output_root=args.output_root.resolve(),
        crop_size_px=args.crop_size,
    )
    result = adapter.predict(request, options)
    report = validate_damage_output(request, manifest, result)
    if not report.valid:
        raise SystemExit("v2 validation failed: " + "; ".join(report.errors))

    result_path = adapter.output_dir_for_event(args.event_id) / "damage_result.json"
    result_path.write_text(
        json.dumps(to_payload(result), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"damage_result={result_path}")
    for name, path in result.artifacts.items():
        print(f"{name}={path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
