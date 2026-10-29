"""把内置或通用模板解析为经过统一校验的洞察分析计划。"""

from dataclasses import replace
from typing import Protocol

from app.core.query_errors import QueryExecutionError
from app.entities.auth import PermissionSnapshot
from app.entities.insight import AnalysisPlan, BlockDefinition
from app.entities.insight_report import InsightReportRequest
from app.entities.insight_template import InsightTemplateDefinition
from app.entities.semantic_model import SemanticModelSnapshot
from app.services.insight_query_planner import validate_analysis_plan


def _report_blocks(include_attribution: bool) -> tuple[BlockDefinition, ...]:
    overview = BlockDefinition("overview", "metric_overview", "指标概览")
    trend = BlockDefinition("trend", "trend", "指标趋势")
    if not include_attribution:
        return (
            overview,
            trend,
            BlockDefinition(
                "summary",
                "ai_summary",
                "智能总结",
                depends_on=("overview", "trend"),
            ),
        )

    contribution = BlockDefinition(
        "change_contribution",
        "change_contribution",
        "变化归因",
        depends_on=("overview",),
    )
    drilldown = BlockDefinition(
        "drilldown",
        "drilldown",
        "逐层下钻",
        depends_on=("change_contribution",),
    )
    graph = BlockDefinition(
        "knowledge_graph",
        "knowledge_graph_context",
        "业务关系背景",
    )
    return (
        overview,
        trend,
        contribution,
        drilldown,
        graph,
        BlockDefinition(
            "summary",
            "ai_summary",
            "智能总结",
            depends_on=(
                "overview",
                "trend",
                "change_contribution",
                "drilldown",
                "knowledge_graph",
            ),
        ),
    )


_BUILTIN_GMV_MONTHLY = InsightTemplateDefinition(
    template_id="builtin.gmv.monthly",
    name="GMV 月度洞察报告",
    metric_member="ecommerce.gmv",
    version=1,
    status="builtin",
    time_dimension="ecommerce.order_date",
    trend_granularity="day",
    blocks=_report_blocks(include_attribution=True),
    drill_dimensions=(
        "ecommerce.region_name",
        "ecommerce.category",
        "ecommerce.brand",
    ),
)
_BUILTIN_TEMPLATES = {_BUILTIN_GMV_MONTHLY.template_id: _BUILTIN_GMV_MONTHLY}


class InsightTemplateProvider(Protocol):
    async def resolve(
        self,
        request: InsightReportRequest,
        snapshot: SemanticModelSnapshot,
        permissions: PermissionSnapshot,
    ) -> AnalysisPlan: ...


class BuiltinInsightTemplateProvider:
    async def resolve(
        self,
        request: InsightReportRequest,
        snapshot: SemanticModelSnapshot,
        permissions: PermissionSnapshot,
    ) -> AnalysisPlan:
        if request.template_id is None:
            time_dimensions = tuple(
                member
                for member in snapshot.members
                if member.member_type == "time_dimension"
                and member.source_column_id in permissions.allowed_columns
            )
            if len(time_dimensions) != 1:
                raise QueryExecutionError(
                    "insight_time_dimension_required",
                    "请明确选择唯一的时间维度",
                    False,
                )
            time_dimension = time_dimensions[0].qualified_name
            variables = request.variables
            blocks = _report_blocks(bool(variables.drill_dimensions))
            trend_granularity = "day"
            top_n = 5
            max_depth = 3
            empty_member_policy = "missing"
            template_version = None
        else:
            template = _BUILTIN_TEMPLATES.get(request.template_id)
            if template is None:
                raise QueryExecutionError(
                    "insight_template_not_found",
                    "未找到指定的洞察模板",
                    False,
                )
            if template.metric_member != request.metric_member:
                raise QueryExecutionError(
                    "insight_template_metric_mismatch",
                    "模板指标与请求指标不一致",
                    False,
                )
            requested_path = request.variables.drill_dimensions
            if requested_path and requested_path != template.drill_dimensions:
                raise QueryExecutionError(
                    "insight_drill_path_locked",
                    "专属模板的下钻路径已锁定",
                    False,
                )
            time_dimension = template.time_dimension
            variables = replace(
                request.variables,
                drill_dimensions=template.drill_dimensions,
            )
            blocks = template.blocks
            trend_granularity = template.trend_granularity
            top_n = template.top_n
            max_depth = template.max_depth
            empty_member_policy = template.empty_member_policy
            template_version = template.version

        plan = AnalysisPlan(
            metric_member=request.metric_member,
            time_dimension=time_dimension,
            variables=variables,
            trend_granularity=trend_granularity,
            blocks=blocks,
            top_n=top_n,
            max_depth=max_depth,
            empty_member_policy=empty_member_policy,
            template_id=request.template_id,
            template_version=template_version,
            template_version_id=None,
        )
        validate_analysis_plan(plan, snapshot, permissions)
        return plan
