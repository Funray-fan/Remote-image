"""R3 基础图层、路网、路线和重点区接口。"""

from datetime import datetime
from pathlib import Path

from remote_image.core.contracts import (
    ContextLayers, ContextQAReport, ContextSources, DecisionRequest,
    NetworkReport, NetworkSpec, PriorityResult, ReviewResult, RoadGraph,
    RoadStateUpdateResult, RouteResult, StudyArea,
)
from remote_image.modules.decision.stage1 import (
    prepare_context_layers as _prepare_context_layers,
    validate_context_layers as _validate_stage1_context_layers,
    validate_network as _validate_network,
)
from remote_image.modules.decision.stage2 import validate_context_layers as _validate_stage2_context_layers


def prepare_context_layers(area: StudyArea, sources: ContextSources, target_crs: str, output_dir: Path) -> ContextLayers:
    return _prepare_context_layers(area, sources, target_crs, output_dir)


def validate_context_layers(
    layers: ContextLayers, event_id: str | StudyArea, *, area: StudyArea | None = None,
) -> ContextQAReport:
    """阶段二接受 event_id；旧阶段一 StudyArea 调用保持兼容。"""
    if isinstance(event_id, StudyArea):
        if area is not None:
            raise ValueError("旧阶段一调用不能重复传入 area")
        return _validate_stage1_context_layers(layers, event_id)
    return _validate_stage2_context_layers(layers, event_id, area=area)


def validate_network(roads_path: Path, spec: NetworkSpec) -> NetworkReport:
    return _validate_network(roads_path, spec)


def build_road_graph(roads_path: Path, spec: NetworkSpec) -> RoadGraph:
    from . import stage3 as _stage3
    return _stage3.build_road_graph(roads_path, spec)


def update_road_states(base_states: Path, review: ReviewResult, as_of: datetime, output_path: Path) -> RoadStateUpdateResult:
    from . import stage3 as _stage3
    return _stage3.update_road_states(base_states, review, as_of, output_path)


def plan_routes(request: DecisionRequest) -> RouteResult:
    from . import stage3 as _stage3
    return _stage3.plan_routes(request)


def rank_priority_areas(request: DecisionRequest, routes: RouteResult) -> PriorityResult:
    from . import stage3 as _stage3
    return _stage3.rank_priority_areas(request, routes)
