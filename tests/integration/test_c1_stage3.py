from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from remote_image.core.config import ConfigError
from remote_image.core.interfaces import run_stage3 as run_stage3_compat
from remote_image.core.validation import validate_payload
from remote_image.workflows.stage3 import (
    STAGE3_STEPS,
    load_stage3_config,
    main,
    run_stage3,
)


ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_CONFIG = ROOT / "configs" / "c1-stage3.example.json"
WORK_ROOT = ROOT / "work" / "tests"


class C1Stage3Tests(unittest.TestCase):
    def setUp(self) -> None:
        WORK_ROOT.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="c1-stage3-", dir=WORK_ROOT)
        self.root = Path(self.temp.name)
        self.config_path = self.root / "stage3.json"
        payload = json.loads(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
        payload["output_dir"] = str(self.root / "outputs")
        self.config_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_end_to_end_runs_fixed_order_and_writes_machine_summary(self) -> None:
        config = load_stage3_config(self.config_path)
        result = run_stage3(config)

        stage_dir = self.root / "outputs" / config.event_id / "stage3"
        summary_path = stage_dir / "summary.json"
        run_report_path = stage_dir / "run_report.json"
        comparison_path = stage_dir / "decision_comparison.json"
        self.assertTrue(summary_path.is_file())
        self.assertTrue(run_report_path.is_file())
        self.assertTrue(comparison_path.is_file())
        self.assertEqual(result.status, "partial")
        self.assertEqual(result.stage, "stage3")

        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        run_report = json.loads(run_report_path.read_text(encoding="utf-8"))
        comparison = json.loads(comparison_path.read_text(encoding="utf-8"))
        validate_payload("PipelineRunResult", summary)
        validate_payload("DecisionComparison", comparison)
        self.assertEqual([item["name"] for item in run_report["steps"]], list(STAGE3_STEPS))
        self.assertTrue(all(item["status"] == "pass" for item in run_report["steps"]))
        self.assertTrue(comparison["inputs_and_parameters_match"])
        self.assertEqual(comparison["comparable_pairs"], [["base", "shelter"]])

        expected_keys = {
            "orthophoto",
            "orthomosaic_asset",
            "ortho_quality",
            "review_result",
            "review.review_result",
            "review.review_qa",
            "before_decision.routes",
            "before_decision",
            "before_decision.priority_areas",
            "road_state_update.effective_road_states",
            "after_decision.routes",
            "after_decision",
            "after_decision.priority_areas",
            "decision_comparison",
            "layer_manifest",
            "summary",
        }
        self.assertTrue(expected_keys <= set(summary["artifacts"]))

        for path in stage_dir.rglob("*.json"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn(str(self.root.resolve()), text, str(path))

    def test_cli_command_runs_end_to_end(self) -> None:
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["--config", str(self.config_path)])
        self.assertEqual(code, 0)
        printed = json.loads(output.getvalue())
        self.assertEqual(printed["stage"], "stage3")
        self.assertIn("summary", printed["artifacts"])

    def test_core_interfaces_entrypoint_delegates(self) -> None:
        config = load_stage3_config(self.config_path)
        result = run_stage3_compat(config)
        self.assertEqual(result.stage, "stage3")
        self.assertIn(result.status, {"partial", "success"})

    def test_failed_step_stops_chain_and_writes_failed_summary(self) -> None:
        payload = json.loads(self.config_path.read_text(encoding="utf-8"))
        payload["module_configs"]["road_state_update"]["callable"] = (
            "remote_image.testing.stage3:missing_update"
        )
        self.config_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        config = load_stage3_config(self.config_path)
        result = run_stage3(config)
        self.assertEqual(result.status, "failed")

        stage_dir = self.root / "outputs" / config.event_id / "stage3"
        report = json.loads((stage_dir / "run_report.json").read_text(encoding="utf-8"))
        self.assertEqual(
            [item["name"] for item in report["steps"]],
            ["orthophoto", "review", "before_decision", "road_state_update"],
        )
        self.assertEqual(report["steps"][-1]["status"], "fail")
        self.assertEqual(report["errors"][0]["step"], "road_state_update")

    def test_incomparable_before_after_is_rejected(self) -> None:
        payload = json.loads(self.config_path.read_text(encoding="utf-8"))
        payload["module_configs"]["comparison"]["kwargs"]["inputs_match"] = False
        self.config_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        config = load_stage3_config(self.config_path)
        result = run_stage3(config)
        self.assertEqual(result.status, "failed")
        report_path = self.root / "outputs" / config.event_id / "stage3" / "run_report.json"
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["errors"][0]["step"], "comparison")
        self.assertIn("不一致", report["errors"][0]["message"])

    def test_non_stage3_or_missing_role_config_is_rejected(self) -> None:
        payload = json.loads(self.config_path.read_text(encoding="utf-8"))
        payload["stage"] = "stage2"
        self.config_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(ConfigError):
            load_stage3_config(self.config_path)

        payload["stage"] = "stage3"
        del payload["module_configs"]["comparison"]
        self.config_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        with self.assertRaisesRegex(ConfigError, "comparison"):
            load_stage3_config(self.config_path)


if __name__ == "__main__":
    unittest.main()
