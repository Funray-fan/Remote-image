"""V2 runtime adapter for the trained hierarchical building-damage model."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import math
import re
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.nn.functional as functional

from remote_image.core.contracts import (
    DamageRequest,
    DamageResult,
    InferenceOptions,
    ModelManifest,
    ResultMeta,
    utc_now,
)
from remote_image.core.damage_validation import (
    validate_damage_output,
    validate_request_for_manifest,
)

from .final_model_loader import FinalModelBundle, load_final_model_bundle


class FinalAdapterError(ValueError):
    """Raised when a real Stage 2 inference request cannot be completed."""


@dataclass(frozen=True)
class _BuildingCrop:
    building_id: str
    geometry: Any
    pre_image: np.ndarray | None
    post_image: np.ndarray
    building_mask: np.ndarray
    outside_raster: bool


@dataclass
class HierarchicalDamageAdapter:
    """Implement the public v2 ``DamageModel`` protocol."""

    name: str
    version: str
    manifest: ModelManifest
    bundle: FinalModelBundle
    output_root: Path
    device: str
    crop_size_px: int = 160
    crop_padding_px: int = 16
    building_id_field: str = "building_id"

    @classmethod
    def from_manifest(
        cls,
        manifest: ModelManifest,
        *,
        device: str,
        output_root: str | Path,
        crop_size_px: int = 160,
        crop_padding_px: int = 16,
    ) -> "HierarchicalDamageAdapter":
        if crop_size_px <= 0 or crop_padding_px < 0:
            raise FinalAdapterError("crop size must be positive and padding non-negative")
        bundle = load_final_model_bundle(manifest.weights_path, device)
        return cls(
            name=manifest.model_name,
            version=manifest.model_version,
            manifest=manifest,
            bundle=bundle,
            output_root=Path(output_root),
            device=device,
            crop_size_px=crop_size_px,
            crop_padding_px=crop_padding_px,
        )

    def output_dir_for_event(self, event_id: str) -> Path:
        safe_event = re.sub(r"[^A-Za-z0-9._-]+", "_", event_id).strip("._")
        if not safe_event:
            raise FinalAdapterError("event_id cannot produce a valid output directory")
        return self.output_root / safe_event / "stage2"

    def predict(
        self,
        request: DamageRequest,
        options: InferenceOptions | None = None,
    ) -> DamageResult:
        validate_request_for_manifest(request, self.manifest)
        if (request.model_name, request.model_version) != (self.name, self.version):
            raise FinalAdapterError("request model identity does not match the adapter")
        if request.pre_event is None:
            raise FinalAdapterError("the model requires a pre-event raster")
        if request.building_footprints is None:
            raise FinalAdapterError("the model requires building footprints")

        options = self._resolve_options(options)
        target_device = torch.device(options.device or self.device)
        current_device = next(self.bundle.classifier.parameters()).device
        if current_device != target_device:
            self.bundle.classifier.to(target_device)
            self.bundle.localizer.to(target_device)

        try:
            import geopandas as gpd
            import rasterio
        except ImportError as exc:  # pragma: no cover - exercised on GIS hosts
            raise FinalAdapterError(
                "real raster inference requires rasterio, geopandas and shapely"
            ) from exc

        buildings = gpd.read_file(request.building_footprints)
        if buildings.empty:
            raise FinalAdapterError("building footprints contain no features")
        if buildings.crs is None:
            raise FinalAdapterError("building footprints must define a CRS")
        if self.building_id_field not in buildings.columns:
            raise FinalAdapterError(
                f"building footprints require {self.building_id_field!r}"
            )
        building_ids = buildings[self.building_id_field].astype(str).str.strip()
        if (building_ids == "").any():
            raise FinalAdapterError("building IDs must not be empty")
        if building_ids.duplicated().any():
            duplicates = building_ids[building_ids.duplicated()].tolist()
            raise FinalAdapterError(f"duplicate building IDs: {duplicates[:10]}")
        buildings = buildings.copy()
        buildings[self.building_id_field] = building_ids

        with rasterio.open(request.post_event.path) as post_dataset:
            with rasterio.open(request.pre_event.path) as pre_dataset:
                self._validate_rasters(
                    pre_dataset,
                    post_dataset,
                    request,
                    buildings.crs,
                )
                red_indices = self._band_indices(
                    request.post_event.bands,
                    request.pre_event.bands,
                )
                crops = [
                    self._make_crop(
                        pre_dataset,
                        post_dataset,
                        row.geometry,
                        building_id,
                        red_indices,
                    )
                    for building_id, row in zip(
                        buildings[self.building_id_field],
                        buildings.itertuples(index=False),
                    )
                ]
                predictions = self._predict_crops(
                    crops,
                    options,
                    target_device,
                )
                tile_records = self._tile_records(
                    post_dataset,
                    request,
                    int(options.tile_size_px),
                )
                raster_crs = post_dataset.crs
                transform = post_dataset.transform
                raster_width = post_dataset.width
                raster_height = post_dataset.height

        output_dir = self.output_dir_for_event(request.event_id)
        output_dir.mkdir(parents=True, exist_ok=True)
        damage_vector_path = output_dir / "damage_vector.gpkg"
        tile_index_path = output_dir / "tile_index.gpkg"
        metadata_path = output_dir / "metadata.json"
        for path in (damage_vector_path, tile_index_path, metadata_path):
            path.unlink(missing_ok=True)

        records = []
        for building_id, prediction in zip(
            buildings[self.building_id_field],
            predictions,
        ):
            records.append(
                {
                    self.building_id_field: building_id,
                    "event_id": request.event_id,
                    "study_area_id": request.study_area.identifier,
                    "damage_class": prediction["damage_class"],
                    "confidence": prediction["confidence"],
                    "reason": prediction["reason"],
                    "model_name": self.name,
                    "model_version": self.version,
                }
            )
        damage_vector = gpd.GeoDataFrame(
            records,
            geometry=list(buildings.geometry),
            crs=buildings.crs,
        )
        damage_vector.to_file(
            damage_vector_path,
            layer="damage_vector",
            driver="GPKG",
        )

        from shapely.geometry import box

        tile_geometries = []
        tile_records_with_geometry = []
        for record in tile_records:
            row = int(record["row"])
            column = int(record["column"])
            size = int(options.tile_size_px)
            left, top = transform * (column * size, row * size)
            right, bottom = transform * (
                min((column + 1) * size, raster_width),
                min((row + 1) * size, raster_height),
            )
            tile_geometries.append(box(left, bottom, right, top))
            tile_records_with_geometry.append(record)
        tile_index = gpd.GeoDataFrame(
            tile_records_with_geometry,
            geometry=tile_geometries,
            crs=raster_crs,
        )
        tile_index.to_file(
            tile_index_path,
            layer="tile_index",
            driver="GPKG",
        )

        input_asset_ids = tuple(
            dict.fromkeys(
                asset.asset_id
                for asset in (request.pre_event, request.post_event)
                if asset is not None
            )
        )
        meta = ResultMeta(
            schema_version="2.0",
            event_id=request.event_id,
            study_area_id=request.study_area.identifier,
            input_asset_ids=input_asset_ids,
            method=request.task,
            method_version=self.version,
            parameters={
                "inference_options": asdict(options),
                "crop_size_px": self.crop_size_px,
                "crop_padding_px": self.crop_padding_px,
                "building_count": len(buildings),
                "geometry_source": "request_footprints",
            },
            created_at=utc_now(),
            warnings=(
                "Damage grading uses the supplied building footprints.",
                "The packaged localization head is not used to replace supplied footprints.",
            ),
        )
        metadata = {
            "schema_version": meta.schema_version,
            "event_id": meta.event_id,
            "study_area_id": meta.study_area_id,
            "input_asset_ids": list(meta.input_asset_ids),
            "method": meta.method,
            "method_version": meta.method_version,
            "parameters": meta.parameters,
            "created_at": meta.created_at.isoformat(),
            "warnings": list(meta.warnings),
        }
        import json

        metadata_path.write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        result = DamageResult(
            artifacts={
                "damage_vector": damage_vector_path,
                "tile_index": tile_index_path,
                "metadata": metadata_path,
            },
            model_name=self.name,
            model_version=self.version,
            meta=meta,
        )
        report = validate_damage_output(request, self.manifest, result)
        if not report.valid:
            raise FinalAdapterError(
                "generated artifacts violate the v2 handoff: "
                + "; ".join(report.errors)
            )
        return result

    def _resolve_options(
        self,
        options: InferenceOptions | None,
    ) -> InferenceOptions:
        defaults = self.manifest.inference_defaults
        provided = options or InferenceOptions()
        return InferenceOptions(
            tile_size_px=(
                provided.tile_size_px
                if provided.tile_size_px is not None
                else defaults.tile_size_px
                or self.manifest.input_spec.tile_size_px
            ),
            overlap_ratio=(
                provided.overlap_ratio
                if provided.overlap_ratio is not None
                else defaults.overlap_ratio
            ),
            confidence_threshold=(
                provided.confidence_threshold
                if provided.confidence_threshold is not None
                else defaults.confidence_threshold
            ),
            device=provided.device if provided.device is not None else self.device,
            batch_size=(
                provided.batch_size
                if provided.batch_size is not None
                else defaults.batch_size or 1
            ),
        )

    @staticmethod
    def _validate_rasters(
        pre_dataset: Any,
        post_dataset: Any,
        request: DamageRequest,
        footprint_crs: Any,
    ) -> None:
        if pre_dataset.crs is None or post_dataset.crs is None:
            raise FinalAdapterError("input rasters must define a CRS")
        if pre_dataset.crs != post_dataset.crs:
            raise FinalAdapterError("pre-event and post-event raster CRS differ")
        if not _crs_equivalent(footprint_crs, post_dataset.crs):
            raise FinalAdapterError(
                "building footprint CRS does not match the raster CRS: "
                f"footprints={footprint_crs}, raster={post_dataset.crs}"
            )
        if (
            pre_dataset.width != post_dataset.width
            or pre_dataset.height != post_dataset.height
            or not pre_dataset.transform.almost_equals(post_dataset.transform)
        ):
            raise FinalAdapterError(
                "pre-event and post-event rasters must share a pixel grid"
            )
        expected_crs = request.post_event.coordinate_reference_system.casefold()
        if expected_crs != post_dataset.crs.to_string().casefold():
            raise FinalAdapterError(
                "request CRS does not match the post-event raster CRS"
            )

    @staticmethod
    def _band_indices(pre_bands: tuple[str, ...], post_bands: tuple[str, ...]) -> list[int]:
        for required in ("R", "G", "B"):
            if required not in pre_bands or required not in post_bands:
                raise FinalAdapterError(f"missing required band {required}")
        pre_order = tuple(pre_bands.index(name) + 1 for name in ("R", "G", "B"))
        post_order = tuple(post_bands.index(name) + 1 for name in ("R", "G", "B"))
        if pre_order != post_order:
            raise FinalAdapterError("pre/post raster RGB band orders differ")
        return list(post_order)

    def _make_crop(
        self,
        pre_dataset: Any,
        post_dataset: Any,
        geometry: Any,
        building_id: str,
        band_indices: list[int],
    ) -> _BuildingCrop:
        from rasterio.features import geometry_mask
        from rasterio.transform import rowcol
        from rasterio.windows import Window, transform as window_transform

        if geometry is None or geometry.is_empty:
            raise FinalAdapterError(f"building {building_id} has empty geometry")
        min_x, min_y, max_x, max_y = geometry.bounds
        row_min, col_min = rowcol(
            post_dataset.transform,
            min_x,
            max_y,
            op=math.floor,
        )
        row_max, col_max = rowcol(
            post_dataset.transform,
            max_x,
            min_y,
            op=math.ceil,
        )
        shape_width = max(1, col_max - col_min)
        shape_height = max(1, row_max - row_min)
        side = max(
            self.crop_size_px,
            shape_width + 2 * self.crop_padding_px,
            shape_height + 2 * self.crop_padding_px,
        )
        center_col = (col_min + col_max) / 2.0
        center_row = (row_min + row_max) / 2.0
        window = Window(
            center_col - side / 2.0,
            center_row - side / 2.0,
            side,
            side,
        )
        outside = (
            col_max <= 0
            or row_max <= 0
            or col_min >= post_dataset.width
            or row_min >= post_dataset.height
        )
        pre_image = pre_dataset.read(
            band_indices,
            window=window,
            boundless=True,
            fill_value=0,
        )
        post_image = post_dataset.read(
            band_indices,
            window=window,
            boundless=True,
            fill_value=0,
        )
        mask = geometry_mask(
            [geometry.__geo_interface__],
            out_shape=(int(round(window.height)), int(round(window.width))),
            transform=window_transform(window, post_dataset.transform),
            invert=True,
            all_touched=True,
        )
        return _BuildingCrop(
            building_id=building_id,
            geometry=geometry,
            pre_image=np.transpose(pre_image, (1, 2, 0)),
            post_image=np.transpose(post_image, (1, 2, 0)),
            building_mask=mask,
            outside_raster=outside or not bool(mask.any()),
        )

    def _predict_crops(
        self,
        crops: list[_BuildingCrop],
        options: InferenceOptions,
        device: torch.device,
    ) -> list[dict[str, Any]]:
        threshold = float(options.confidence_threshold or 0.0)
        batch_size = int(options.batch_size or 1)
        predictions: list[dict[str, Any]] = []
        class_by_index = {
            int(index): value
            for index, value in self.manifest.object_aggregation.damage_class_map.items()
        }
        if set(class_by_index) != set(range(5)):
            raise FinalAdapterError("class_map indices must be contiguous from 0 to 4")
        normalization = self.manifest.input_spec.normalization
        mean = torch.tensor(
            [
                normalization["mean_r"],
                normalization["mean_g"],
                normalization["mean_b"],
            ],
            dtype=torch.float32,
            device=device,
        ).view(3, 1, 1)
        std = torch.tensor(
            [
                normalization["std_r"],
                normalization["std_g"],
                normalization["std_b"],
            ],
            dtype=torch.float32,
            device=device,
        ).view(3, 1, 1)
        input_scale = float(normalization.get("input_scale", 1.0 / 255.0))

        valid_crops = [crop for crop in crops if not crop.outside_raster]
        invalid_ids = {
            crop.building_id
            for crop in crops
            if crop.outside_raster
        }
        by_id: dict[str, dict[str, Any]] = {
            building_id: {
                "damage_class": "un-classified",
                "confidence": None,
                "reason": "OUTSIDE_RASTER",
            }
            for building_id in invalid_ids
        }
        for offset in range(0, len(valid_crops), batch_size):
            batch = valid_crops[offset : offset + batch_size]
            pre_batch = torch.stack(
                [self._prepare_image(crop.pre_image, input_scale, mean, std) for crop in batch]
            ).to(device)
            post_batch = torch.stack(
                [self._prepare_image(crop.post_image, input_scale, mean, std) for crop in batch]
            ).to(device)
            mask_batch = torch.stack(
                [self._prepare_mask(crop.building_mask) for crop in batch]
            ).to(device)
            with torch.inference_mode():
                outputs = self.bundle.classifier(pre_batch, post_batch, mask_batch)
                damage_probabilities = torch.softmax(
                    outputs["damage_logits"], dim=1
                ).float().cpu().numpy()
                severity_probabilities = torch.softmax(
                    outputs["severity_logits"], dim=1
                ).float().cpu().numpy()
            for index, crop in enumerate(batch):
                by_id[crop.building_id] = choose_damage_class(
                    damage_probabilities[index],
                    severity_probabilities[index],
                    confidence_threshold=threshold,
                    class_by_index=class_by_index,
                )
        for crop in crops:
            predictions.append(by_id[crop.building_id])
        return predictions

    def _prepare_image(
        self,
        image: np.ndarray,
        input_scale: float,
        mean: torch.Tensor,
        std: torch.Tensor,
    ) -> torch.Tensor:
        tensor = torch.from_numpy(image.astype(np.float32, copy=False))
        tensor = tensor.permute(2, 0, 1)
        tensor = functional.interpolate(
            tensor.unsqueeze(0),
            size=(self.crop_size_px, self.crop_size_px),
            mode="bilinear",
            align_corners=False,
        ).squeeze(0)
        return ((tensor * input_scale) - mean.cpu()) / std.cpu()

    def _prepare_mask(self, mask: np.ndarray) -> torch.Tensor:
        tensor = torch.from_numpy(mask.astype(np.float32, copy=False))
        return functional.interpolate(
            tensor.unsqueeze(0).unsqueeze(0),
            size=(self.crop_size_px, self.crop_size_px),
            mode="nearest",
        ).squeeze(0)

    @staticmethod
    def _tile_records(
        dataset: Any,
        request: DamageRequest,
        tile_size: int,
    ) -> list[dict[str, Any]]:
        x_starts = list(range(0, dataset.width, tile_size))
        y_starts = list(range(0, dataset.height, tile_size))
        records = []
        for row, y in enumerate(y_starts):
            for column, x in enumerate(x_starts):
                records.append(
                    {
                        "event_id": request.event_id,
                        "study_area_id": request.study_area.identifier,
                        "tile_id": f"tile_r{row}_c{column}",
                        "row": row,
                        "column": column,
                    }
                )
        return records


def choose_damage_class(
    damage_probabilities: np.ndarray,
    severity_probabilities: np.ndarray,
    *,
    confidence_threshold: float,
    class_by_index: dict[int, str],
) -> dict[str, Any]:
    """Combine hierarchical heads into one public class and confidence."""

    damage = np.asarray(damage_probabilities, dtype=np.float64)
    severity = np.asarray(severity_probabilities, dtype=np.float64)
    if damage.shape != (2,) or severity.shape != (3,):
        raise FinalAdapterError("hierarchical probabilities have invalid shapes")
    if not np.isclose(damage.sum(), 1.0, atol=1e-4):
        raise FinalAdapterError("damage probabilities must sum to one")
    if not np.isclose(severity.sum(), 1.0, atol=1e-4):
        raise FinalAdapterError("severity probabilities must sum to one")
    if not 0.0 <= confidence_threshold <= 1.0:
        raise FinalAdapterError("confidence threshold must be in [0,1]")
    if float(damage[0]) >= float(damage[1]):
        class_index = 0
        confidence = float(damage[0])
    else:
        severity_index = int(np.argmax(severity))
        class_index = severity_index + 1
        confidence = float(damage[1] * severity[severity_index])
    if confidence < confidence_threshold:
        return {
            "damage_class": "un-classified",
            "confidence": confidence,
            "reason": "BELOW_CONFIDENCE_THRESHOLD",
        }
    return {
        "damage_class": class_by_index[class_index],
        "confidence": confidence,
        "reason": None,
    }


def _crs_equivalent(left: Any, right: Any) -> bool:
    """Compare equivalent CRS definitions, including CRS84 versus EPSG:4326."""

    try:
        if left.equals(right):
            return True
    except TypeError:
        pass
    try:
        left_epsg = left.to_epsg()
        right_epsg = right.to_epsg()
    except (AttributeError, ValueError):
        return False
    return left_epsg is not None and left_epsg == right_epsg


def make_final_damage_loader(
    *,
    output_root: str | Path,
    crop_size_px: int = 160,
    crop_padding_px: int = 16,
):
    """Return a C1-compatible loader factory."""

    def load(manifest: ModelManifest, device: str) -> HierarchicalDamageAdapter:
        return HierarchicalDamageAdapter.from_manifest(
            manifest,
            device=device,
            output_root=output_root,
            crop_size_px=crop_size_px,
            crop_padding_px=crop_padding_px,
        )

    return load
