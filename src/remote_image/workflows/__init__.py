"""端到端流程编排，避免业务模块彼此直接耦合。"""

from pathlib import Path

from remote_image.core.contracts import PipelineConfig, PipelineRunResult

from .damage import load_model, register_model, register_model_loader, run_damage


def load_stage3_config(path: str | Path) -> PipelineConfig:
    from .stage3 import load_stage3_config as load

    return load(path)


def run_stage3(config: PipelineConfig) -> PipelineRunResult:
    from .stage3 import run_stage3 as run

    return run(config)


def write_run_summary(result: PipelineRunResult, output_path: str | Path) -> Path:
    from .stage3 import write_run_summary as write

    return write(result, output_path)


def load_stage4_config(path: Path, project_root: Path):
    from .stage4 import load_stage4_config as load

    return load(path, project_root)


def run_stage4(config):
    from .stage4 import run_stage4 as run

    return run(config)


def assemble_decision(routes, priority, road_network: Path, rescue_points: Path, output_dir: Path):
    from .stage4 import assemble_decision as assemble

    return assemble(routes, priority, road_network, rescue_points, output_dir)


__all__ = [
    "load_model",
    "register_model",
    "register_model_loader",
    "run_damage",
    "load_stage3_config",
    "run_stage3",
    "write_run_summary",
    "load_stage4_config",
    "run_stage4",
    "assemble_decision",
]

