"""洞察分析计划的确定性校验与 Metric Query 派生。"""

from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone
from typing import Literal

from app.agent.metric_query import validate_metric_query_result
from app.conf.app_config import app_config
from app.entities.auth import PermissionSnapshot
from app.entities.cube_member import CubeMember
from app.entities.insight import AnalysisPlan, BlockDefinition
from app.entities.metric_query import (
    MetricFilter,
    MetricQueryDecision,
    TimeGranularity,
)
from app.entities.semantic_model import SemanticModelSnapshot
from app.services.insight_attribution import supports_additive_attribution

_SHANGHAI_TIMEZONE = timezone(timedelta(hours=8), "Asia/Shanghai")
_NON_ADDITIVE_BLOCK_TYPES = {
    "metric_overview",
    "trend",
    "static_text",
    "ai_summary",
}


def _period_days(period) -> int:
    start = date.fromisoformat(period.start)
    end = date.fromisoformat(period.end)
    return (end - start).days + 1


def _period_includes_open_day(period, today: date) -> bool:
    start = date.fromisoformat(period.start)
    end = date.fromisoformat(period.end)
    return start <= today <= end


def _assert_acyclic_blocks(blocks: tuple[BlockDefinition, ...]) -> None:
    dependencies = {}
    for block in blocks:
        if block.block_id in dependencies:
            raise ValueError("duplicate block id")
        dependencies[block.block_id] = block.depends_on

    states: dict[str, int] = {}

    def visit(block_id: str) -> None:
        state = states.get(block_id, 0)
        if state == 1:
            raise ValueError("cyclic block dependency")
        if state == 2:
            return
        states[block_id] = 1
        for dependency in dependencies[block_id]:
            if dependency not in dependencies:
                raise ValueError("unknown block dependency")
            visit(dependency)
        states[block_id] = 2

    for block_id in dependencies:
        visit(block_id)


def validate_analysis_plan(
    plan: AnalysisPlan,
    snapshot: SemanticModelSnapshot,
    permissions: PermissionSnapshot,
    today: date | None = None,
) -> None:
    """在任何查询执行前校验周期、语义、权限和块依赖。"""

    if not permissions.allowed_department_ids:
        raise ValueError("no data scope")
    current_days = _period_days(plan.variables.current_period)
    comparison_days = _period_days(plan.variables.comparison_period)
    if current_days <= 0 or comparison_days <= 0 or current_days != comparison_days:
        raise ValueError("periods are not comparable")
    current_date = today or datetime.now(_SHANGHAI_TIMEZONE).date()
    if date.fromisoformat(
        plan.variables.current_period.start
    ) > current_date or _period_includes_open_day(
        plan.variables.current_period, current_date
    ):
        raise ValueError("current period is incomplete")

    members = {member.qualified_name: member for member in snapshot.members}
    measure = members.get(plan.metric_member)
    if measure is None or measure.member_type != "measure":
        raise ValueError("metric is not in active semantic snapshot")
    if plan.metric_member not in permissions.allowed_metrics:
        raise ValueError("metric is not permitted")

    requires_attribution = bool(plan.variables.drill_dimensions) or any(
        block.block_type
        in {"structure_contribution", "change_contribution", "drilldown"}
        for block in plan.blocks
    )
    is_additive = supports_additive_attribution(measure.measure.aggregation_type)
    if requires_attribution and not is_additive:
        raise ValueError("unsupported additive metric")
    if not is_additive and any(
        block.block_type not in _NON_ADDITIVE_BLOCK_TYPES for block in plan.blocks
    ):
        raise ValueError("unsupported non-additive block")
    if len(plan.variables.drill_dimensions) > plan.max_depth or plan.max_depth > 3:
        raise ValueError("invalid drill depth")
    if len(set(plan.variables.drill_dimensions)) != len(
        plan.variables.drill_dimensions
    ):
        raise ValueError("duplicate drill dimension")

    filter_members = tuple(item.member for item in plan.variables.filters)
    for name in (
        plan.time_dimension,
        *plan.variables.drill_dimensions,
        *filter_members,
    ):
        member = members.get(name)
        if member is None:
            raise ValueError("dimension is not in active semantic snapshot")
        if member.source_column_id not in permissions.allowed_columns:
            raise ValueError("dimension is not permitted")
    if members[plan.time_dimension].member_type != "time_dimension":
        raise ValueError("invalid time dimension")

    for block in plan.blocks:
        if len(block.depends_on) != len(set(block.depends_on)):
            raise ValueError("duplicate block dependency")
    _assert_acyclic_blocks(plan.blocks)


def _filter_dict(item: MetricFilter) -> dict:
    result = {"member": item.member, "operator": item.operator}
    if item.values is not None:
        result["values"] = list(item.values)
    return result


def _build_query(
    plan: AnalysisPlan,
    period: Literal["current", "comparison"],
    member_catalog: Mapping[str, CubeMember],
    *,
    granularity: TimeGranularity | None = None,
    extra_dimensions: tuple[str, ...] = (),
    extra_filters: tuple[MetricFilter, ...] = (),
) -> MetricQueryDecision:
    time_range = (
        plan.variables.current_period
        if period == "current"
        else plan.variables.comparison_period
    )
    time = {
        "dimension": plan.time_dimension,
        "range": {
            "type": "absolute",
            "start": time_range.start,
            "end": time_range.end,
        },
    }
    if granularity is not None:
        time["granularity"] = granularity
    raw = {
        "status": "matched",
        "query": {
            "measures": [plan.metric_member],
            "dimensions": list(extra_dimensions),
            "filters": [
                _filter_dict(item) for item in (*plan.variables.filters, *extra_filters)
            ],
            "time": time,
            "limit": app_config.cube.max_limit,
        },
    }
    return validate_metric_query_result(
        raw,
        [plan.metric_member],
        member_catalog,
        max_limit=app_config.cube.max_limit,
    )


def build_period_query(
    plan: AnalysisPlan,
    period: Literal["current", "comparison"],
    member_catalog: Mapping[str, CubeMember],
    *,
    extra_dimensions: tuple[str, ...] = (),
    extra_filters: tuple[MetricFilter, ...] = (),
) -> MetricQueryDecision:
    """派生本期或基期查询，并继承全部报告过滤条件。"""

    return _build_query(
        plan,
        period,
        member_catalog,
        extra_dimensions=extra_dimensions,
        extra_filters=extra_filters,
    )


def build_trend_query(
    plan: AnalysisPlan,
    member_catalog: Mapping[str, CubeMember],
    *,
    extra_dimensions: tuple[str, ...] = (),
    extra_filters: tuple[MetricFilter, ...] = (),
) -> MetricQueryDecision:
    """派生使用本期完整范围的趋势查询。"""

    return _build_query(
        plan,
        "current",
        member_catalog,
        granularity=plan.trend_granularity,
        extra_dimensions=extra_dimensions,
        extra_filters=extra_filters,
    )


def next_drill_dimension(plan: AnalysisPlan, path: tuple[str, ...]) -> str | None:
    """按已确认的模板路径返回下一层维度。"""

    if len(path) >= len(plan.variables.drill_dimensions):
        return None
    return plan.variables.drill_dimensions[len(path)]
