from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import sys
import tempfile
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PACKAGE_ROOT / "src"))

from remote_image.core.contracts import (  # noqa: E402
    DamageRequest,
    DamageResult,
    InferenceOptions,
    RasterAsset,
    ResultMeta,
    StudyArea,
)
from remote_image.core.model_manifest import load_model_manifest  # noqa: E402
from remote_image.core.serialization import to_payload  # noqa: E402
from remote_image.core.validation import validate_contract  # noqa: E402
from remote_image.modules.damage.uav import (  # noqa: E402
    UavInferenceDisabled,
    check_applicability,
    predict_uav,
)


MANIFEST_PATH = (
    PACKAGE_ROOT
    / "tests"
    / "fixtures"
    / "stage2_synthetic"
    / "model_manifest.json"
)
NOW = datetime(2026, 12, 14, 4, 0, tzinfo=timezone.utc)


def make_asset(
    *,
    source_type: str = "uav_orthomosaic",
    bands: tuple[str, ...] = ("R", "G", "B"),
    pixel_size_m: float | None = 0.2,
    acquired_at: datetime | None = datetime(
        2026,
        12,
        13,
        4,
        0,
        tzinfo=timezone.utc,
    ),
    is_substitute: bool = False,
) -> RasterAsset:
    return RasterAsset(
        asset_id="uav-post",
        path=Path("synthetic/uav.tif"),
        acquired_at=acquired_at,
        source="test fixture",
        coordinate_reference_system="EPSG:32650",
        pixel_size_m=pixel_size_m,
        bands=bands,
        footprint=None,
        source_type=source_type,
        is_substitute=is_substitute,
        quality_notes=None,
    )


def make_request(post: RasterAsset, *, pre_event: RasterAsset | None = None) -> DamageRequest:
    manifest = load_model_manifest(MANIFEST_PATH, project_root=PACKAGE_ROOT)
    return DamageRequest(
        event_id="stage3-fixture",
        study_area=StudyArea(
            identifier="stage3-area",
            boundary="synthetic/area.geojson",
            coordinate_reference_system="EPSG:32650",
        ),
        post_event=post,
        pre_event=pre_event,
        building_footprints=Path("synthetic/buildings.geojson"),
        model_name=manifest.model_name,
        model_version=manifest.model_version,
        task=manifest.task,
    )


class UavApplicabilityTests(unittest.TestCase):
    def setUp(self) -> None:
        base = load_model_manifest(MANIFEST_PATH, project_root=PACKAGE_ROOT)
        self.manifest = replace(
            base,
            input_spec=replace(
                base.input_spec,
                sensors=("uav_orthomosaic",),
                requires_pre_event=False,
            ),
        )

    def test_all_four_checks_must_pass(self) -> None:
        report = check_applicability(self.manifest, make_asset(), now=NOW)
        self.assertEqual("applicable", report.applicability)
        self.assertEqual("pass", report.status)
        self.assertEqual(
            ["sensor", "bands", "pixel_resolution", "acquisition_time"],
            [item.name for item in report.checks],
        )
        self.assertTrue(report.metrics["inference_enabled"])
        validate_contract(report)

    def test_public_package_exports_exact_interface_names(self) -> None:
        from remote_image.modules.damage import (
            check_applicability as package_check,
            predict_uav as package_predict,
        )

        self.assertIs(check_applicability, package_check)
        self.assertIs(predict_uav, package_predict)

    def test_wrong_sensor_disables_inference(self) -> None:
        report = check_applicability(self.manifest, make_asset(source_type="satellite"), now=NOW)
        self.assertEqual("not_applicable", report.applicability)
        self.assertEqual("fail", report.status)
        self.assertFalse(report.metrics["inference_enabled"])
        self.assertIn("sensor", report.metrics["failed_checks"])

    def test_missing_required_band_disables_inference(self) -> None:
        report = check_applicability(
            self.manifest,
            make_asset(bands=("R", "G")),
            now=NOW,
        )
        self.assertEqual("not_applicable", report.applicability)
        bands = next(item for item in report.checks if item.name == "bands")
        self.assertEqual(["B"], bands.actual["missing"])

    def test_resolution_outside_manifest_range_disables_inference(self) -> None:
        report = check_applicability(
            self.manifest,
            make_asset(pixel_size_m=4.0),
            now=NOW,
        )
        self.assertEqual("not_applicable", report.applicability)

    def test_missing_resolution_or_time_is_unknown(self) -> None:
        for asset in (
            make_asset(pixel_size_m=None),
            make_asset(acquired_at=None),
        ):
            with self.subTest(asset=asset):
                report = check_applicability(self.manifest, asset, now=NOW)
                self.assertEqual("unknown", report.applicability)
                self.assertEqual("warning", report.status)
                self.assertFalse(report.metrics["inference_enabled"])

    def test_future_acquisition_time_is_rejected(self) -> None:
        report = check_applicability(
            self.manifest,
            make_asset(acquired_at=NOW + timedelta(days=1)),
            now=NOW,
        )
        self.assertEqual("not_applicable", report.applicability)
        temporal = next(
            item for item in report.checks if item.name == "acquisition_time"
        )
        self.assertEqual("fail", temporal.status)

    def test_substitute_asset_runs_but_carries_accuracy_warning(self) -> None:
        report = check_applicability(
            self.manifest,
            make_asset(is_substitute=True),
            now=NOW,
        )
        self.assertEqual("applicable", report.applicability)
        self.assertTrue(any("is_substitute=true" in warning for warning in report.warnings))


class GuardedUavPredictionTests(unittest.TestCase):
    def setUp(self) -> None:
        base = load_model_manifest(MANIFEST_PATH, project_root=PACKAGE_ROOT)
        self.manifest = replace(
            base,
            input_spec=replace(
                base.input_spec,
                sensors=("uav_orthomosaic",),
                requires_pre_event=False,
            ),
        )

    def test_predictor_is_not_called_when_applicability_fails(self) -> None:
        calls = []
        request = make_request(make_asset(source_type="satellite"))

        def predictor(request, options):
            calls.append((request, options))
            raise AssertionError("predictor must not be called")

        with self.assertRaises(UavInferenceDisabled) as context:
            predict_uav(
                request,
                InferenceOptions(device="cpu"),
                manifest=self.manifest,
                predictor=predictor,
                now=NOW,
            )
        self.assertEqual("not_applicable", context.exception.report.applicability)
        self.assertEqual([], calls)

    def test_predictor_is_not_called_when_time_is_unverified(self) -> None:
        calls = []
        request = make_request(make_asset(acquired_at=None))

        with self.assertRaises(UavInferenceDisabled):
            predict_uav(
                request,
                InferenceOptions(device="cpu"),
                manifest=self.manifest,
                predictor=lambda *_args: calls.append(True),
                now=NOW,
            )
        self.assertEqual([], calls)

    def test_applicable_request_records_audit_report(self) -> None:
        calls = []

        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir)

            def predictor(request, options):
                calls.append((request, options))
                metadata_path = output_dir / "metadata.json"
                metadata = ResultMeta(
                    schema_version="2.0",
                    event_id=request.event_id,
                    study_area_id=request.study_area.identifier,
                    input_asset_ids=(request.post_event.asset_id,),
                    method=request.task,
                    method_version=request.model_version,
                    parameters={},
                    created_at=NOW,
                    warnings=(),
                )
                metadata_path.write_text(
                    json.dumps(to_payload(metadata), ensure_ascii=False),
                    encoding="utf-8",
                )
                return DamageResult(
                    artifacts={"metadata": metadata_path},
                    model_name=request.model_name,
                    model_version=request.model_version,
                    meta=metadata,
                )

            request = make_request(make_asset(is_substitute=True))
            result = predict_uav(
                request,
                InferenceOptions(device="cpu"),
                manifest=self.manifest,
                predictor=predictor,
                now=NOW,
            )
            report_path = output_dir / "uav_applicability.json"
            self.assertTrue(report_path.is_file())
            self.assertEqual(1, len(calls))
            self.assertEqual(
                "applicable",
                result.meta.parameters["uav_applicability"]["applicability"],
            )
            self.assertTrue(any("substitute" in item for item in result.meta.warnings))


if __name__ == "__main__":
    unittest.main(verbosity=2)
