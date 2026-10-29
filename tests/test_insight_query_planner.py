from dataclasses import replace
from datetime import date, datetime, timedelta

import pytest

from app.entities.auth import PermissionSnapshot
from app.entities.cube_member import CubeMember
from app.entities.insight import AnalysisPlan, BlockDefinition, ReportVariables
from app.entities.metric_query import AbsoluteTimeRange, MetricFilter
from app.entities.semantic_model import (
    SemanticDimensionDefinition,
    SemanticMeasureDefinition,
    SemanticMember,
    SemanticModelSnapshot,
)
from app.services import insight_query_planner as query_planner
from app.services.insight_query_planner import (
    build_period_query,
    build_trend_query,
    next_drill_dimension,
    validate_analysis_plan,
)

TODAY = date(2026, 9, 8)
MEMBER_SPECS = {
    "ecommerce.gmv": ("measure", "number", "fact_order.amount"),
    "ecommerce.order_date": (
        "time_dimension",
        "time",
        "fact_order.order_date",
    ),
    "ecommerce.channel_name": (
        "dimension",
        "string",
        "dim_channel.channel_name",
    ),
    "ecommerce.region_name": (
        "dimension",
        "string",
        "dim_region.region_name",
    ),
    "ecommerce.category_name": (
        "dimension",
        "string",
        "dim_product.category_name",
    ),
    "ecommerce.brand_name": (
        "dimension",
        "string",
        "dim_product.brand_name",
    ),
}


def _cube_member(name, member_type, data_type, source_column_id):
    return CubeMember(
        name=name,
        cube_name="ecommerce",
        member_type=member_type,
        data_type=data_type,
        title=name,
        description="",
        aliases=[],
        ai_context="",
        source_column_id=source_column_id,
        filterable=member_type == "dimension",
    )


def _semantic_member(
    name,
    member_type,
    data_type,
    source_column_id,
    aggregation_type="sum",
):
    is_measure = member_type == "measure"
    return SemanticMember(
        release_version="release-1",
        member_id=name,
        cube_name="ecommerce",
        member_name=name.split(".", 1)[1],
        member_type=member_type,
        title=name,
        description="",
        data_type=data_type,
        source_column_id=source_column_id,
        ai_context="",
        aliases=(),
        filterable=member_type == "dimension",
        groupable=not is_measure,
        measure=(
            SemanticMeasureDefinition(
                expression="SUM(amount)",
                aggregation_type=aggregation_type,
            )
            if is_measure
            else None
        ),
        dimension=(
            SemanticDimensionDefinition(
                dimension_type=(
                    "time" if member_type == "time_dimension" else data_type
                ),
                time_granularity=("day" if member_type == "time_dimension" else None),
                primary_key=False,
            )
            if not is_measure
            else None
        ),
    )


def _replace_measure_aggregation(snapshot, metric_member, aggregation_type):
    members = []
    for member in snapshot.members:
        if member.qualified_name != metric_member:
            members.append(member)
            continue
        assert member.measure is not None
        members.append(
            replace(
                member,
                measure=replace(
                    member.measure,
                    aggregation_type=aggregation_type,
                ),
            )
        )
    return replace(snapshot, members=tuple(members))


def _descriptive_plan(plan):
    return replace(
        plan,
        variables=replace(plan.variables, drill_dimensions=()),
        blocks=(
            BlockDefinition("overview", "metric_overview", "指标概览"),
            BlockDefinition("trend", "trend", "指标趋势"),
            BlockDefinition("notes", "static_text", "口径说明"),
            BlockDefinition(
                "summary",
                "ai_summary",
                "智能总结",
                depends_on=("overview", "trend"),
            ),
        ),
    )


@pytest.fixture
def catalog():
    return {name: _cube_member(name, *spec) for name, spec in MEMBER_SPECS.items()}


@pytest.fixture
def snapshot():
    return SemanticModelSnapshot(
        release_version="release-1",
        cubes=(),
        joins=(),
        members=tuple(
            _semantic_member(name, *spec) for name, spec in MEMBER_SPECS.items()
        ),
    )


@pytest.fixture
def permissions():
    return PermissionSnapshot(
        policy_version=1,
        allowed_metrics=frozenset({"ecommerce.gmv"}),
        allowed_tables=frozenset(),
        allowed_columns=frozenset(spec[2] for spec in MEMBER_SPECS.values()),
        allowed_department_ids=frozenset({"D001"}),
        sql_fallback_allowed=False,
    )


@pytest.fixture
def plan():
    return AnalysisPlan(
        metric_member="ecommerce.gmv",
        time_dimension="ecommerce.order_date",
        variables=ReportVariables(
            current_period=AbsoluteTimeRange("2026-09-01", "2026-09-07"),
            comparison_period=AbsoluteTimeRange("2026-08-25", "2026-08-31"),
            filters=(MetricFilter("ecommerce.channel_name", "equals", ("线上",)),),
            drill_dimensions=("ecommerce.region_name",),
        ),
        trend_granularity="day",
        blocks=(
            BlockDefinition("overview", "metric_overview", "指标概览"),
            BlockDefinition("trend", "trend", "指标趋势"),
            BlockDefinition(
                "contribution",
                "change_contribution",
                "变化归因",
                depends_on=("overview",),
            ),
            BlockDefinition(
                "summary",
                "ai_summary",
                "智能总结",
                depends_on=("overview", "trend", "contribution"),
            ),
        ),
    )


@pytest.mark.parametrize("aggregation_type", ["sum", "count"])
def test_sum_and_count_metrics_can_auto_attribute(
    plan, snapshot, permissions, aggregation_type
):
    snapshot = _replace_measure_aggregation(snapshot, "ecommerce.gmv", aggregation_type)

    validate_analysis_plan(plan, snapshot, permissions, today=TODAY)


def test_only_sum_and_count_metrics_can_auto_attribute(plan, snapshot, permissions):
    snapshot = _replace_measure_aggregation(snapshot, "ecommerce.gmv", "number")

    with pytest.raises(ValueError, match="unsupported additive metric"):
        validate_analysis_plan(plan, snapshot, permissions, today=TODAY)


def test_count_distinct_metric_allows_descriptive_analysis(
    plan, snapshot, permissions, catalog
):
    snapshot = _replace_measure_aggregation(snapshot, "ecommerce.gmv", "count_distinct")
    plan = _descriptive_plan(plan)

    validate_analysis_plan(plan, snapshot, permissions, today=TODAY)
    decision = build_trend_query(plan, catalog)

    assert decision.status == "matched"


def test_count_distinct_metric_rejects_contribution_block(plan, snapshot, permissions):
    snapshot = _replace_measure_aggregation(snapshot, "ecommerce.gmv", "count_distinct")
    plan = _descriptive_plan(plan)
    plan = replace(
        plan,
        blocks=(
            *plan.blocks,
            BlockDefinition(
                "contribution",
                "structure_contribution",
                "结构贡献",
            ),
        ),
    )

    with pytest.raises(ValueError, match="unsupported additive metric"):
        validate_analysis_plan(plan, snapshot, permissions, today=TODAY)


def test_count_distinct_metric_rejects_knowledge_graph_block(
    plan, snapshot, permissions
):
    snapshot = _replace_measure_aggregation(snapshot, "ecommerce.gmv", "count_distinct")
    plan = _descriptive_plan(plan)
    plan = replace(
        plan,
        blocks=(
            *plan.blocks,
            BlockDefinition(
                "graph",
                "knowledge_graph_context",
                "图谱背景",
            ),
        ),
    )

    with pytest.raises(ValueError, match="unsupported non-additive block"):
        validate_analysis_plan(plan, snapshot, permissions, today=TODAY)


def test_period_query_preserves_filters_and_changes_only_time(plan, catalog):
    current = build_period_query(plan, "current", catalog)
    comparison = build_period_query(plan, "comparison", catalog)

    assert comparison.status == "matched"
    assert comparison.query is not None
    assert comparison.cube_query is not None
    assert comparison.query.measures == ("ecommerce.gmv",)
    assert comparison.query.filters == plan.variables.filters
    assert comparison.query.time is not None
    assert comparison.query.time.range == plan.variables.comparison_period
    assert current.query is not None
    assert current.query.filters == comparison.query.filters
    assert current.query.dimensions == comparison.query.dimensions
    assert current.query.limit == comparison.query.limit
    assert comparison.cube_query["timeDimensions"][0]["dateRange"] == [
        "2026-08-25",
        "2026-08-31",
    ]


def test_drill_query_appends_one_dimension_and_parent_filter(plan, catalog):
    decision = build_period_query(
        plan,
        "current",
        catalog,
        extra_dimensions=("ecommerce.region_name",),
        extra_filters=(MetricFilter("ecommerce.region_name", "equals", ("华东",)),),
    )

    assert decision.query is not None
    assert decision.query.dimensions == ("ecommerce.region_name",)
    assert decision.query.filters[:-1] == plan.variables.filters
    assert decision.query.filters[-1].values == ("华东",)


def test_trend_query_uses_current_period_and_granularity(plan, catalog):
    decision = build_trend_query(plan, catalog)

    assert decision.query is not None
    assert decision.cube_query is not None
    assert decision.query.time is not None
    assert decision.query.time.range == plan.variables.current_period
    assert decision.query.time.granularity == plan.trend_granularity
    assert decision.cube_query["timeDimensions"] == [
        {
            "dimension": "ecommerce.order_date",
            "dateRange": ["2026-09-01", "2026-09-07"],
            "granularity": "day",
        }
    ]


def test_set_filter_omits_values_from_raw_and_cube_queries(plan, catalog):
    plan = replace(
        plan,
        variables=replace(
            plan.variables,
            filters=(MetricFilter("ecommerce.channel_name", "is_set", None),),
        ),
    )

    decision = build_period_query(plan, "current", catalog)

    assert decision.query is not None
    assert decision.cube_query is not None
    assert decision.query.filters[0].values is None
    assert decision.cube_query["filters"] == [
        {"member": "ecommerce.channel_name", "operator": "set"}
    ]


def test_next_drill_dimension_follows_path_and_stops_at_end(plan):
    plan = replace(
        plan,
        variables=replace(
            plan.variables,
            drill_dimensions=(
                "ecommerce.region_name",
                "ecommerce.category_name",
            ),
        ),
    )

    assert next_drill_dimension(plan, ()) == "ecommerce.region_name"
    assert (
        next_drill_dimension(plan, ("ecommerce.region_name",))
        == "ecommerce.category_name"
    )
    assert next_drill_dimension(plan, ("region", "category")) is None


def test_dimension_permission_is_checked_from_source_column(
    plan, snapshot, permissions
):
    permissions = replace(permissions, allowed_columns=frozenset())

    with pytest.raises(ValueError, match="dimension is not permitted"):
        validate_analysis_plan(plan, snapshot, permissions, today=TODAY)


def test_metric_permission_is_required(plan, snapshot, permissions):
    permissions = replace(permissions, allowed_metrics=frozenset())

    with pytest.raises(ValueError, match="metric is not permitted"):
        validate_analysis_plan(plan, snapshot, permissions, today=TODAY)


def test_periods_must_have_equal_complete_lengths(plan, snapshot, permissions):
    plan = replace(
        plan,
        variables=replace(
            plan.variables,
            comparison_period=replace(
                plan.variables.comparison_period,
                end="2026-08-30",
            ),
        ),
    )

    with pytest.raises(ValueError, match="periods are not comparable"):
        validate_analysis_plan(plan, snapshot, permissions, today=TODAY)


def test_current_period_must_be_complete(plan, snapshot, permissions):
    with pytest.raises(ValueError, match="current period is incomplete"):
        validate_analysis_plan(
            plan,
            snapshot,
            permissions,
            today=date(2026, 9, 7),
        )


def test_future_current_period_is_incomplete(plan, snapshot, permissions):
    plan = replace(
        plan,
        variables=replace(
            plan.variables,
            current_period=AbsoluteTimeRange("2026-09-09", "2026-09-15"),
        ),
    )

    with pytest.raises(ValueError, match="current period is incomplete"):
        validate_analysis_plan(plan, snapshot, permissions, today=TODAY)


def test_equal_length_inverted_periods_are_not_comparable(plan, snapshot, permissions):
    plan = replace(
        plan,
        variables=replace(
            plan.variables,
            current_period=AbsoluteTimeRange("2026-09-07", "2026-09-01"),
            comparison_period=AbsoluteTimeRange("2026-08-31", "2026-08-25"),
        ),
    )

    with pytest.raises(ValueError, match="periods are not comparable"):
        validate_analysis_plan(plan, snapshot, permissions, today=TODAY)


def test_default_current_date_uses_shanghai_timezone(
    plan, snapshot, permissions, monkeypatch
):
    class FixedDatetime:
        @classmethod
        def now(cls, timezone):
            assert timezone.tzname(None) == "Asia/Shanghai"
            assert timezone.utcoffset(None) == timedelta(hours=8)
            return datetime(2026, 9, 8, tzinfo=timezone)

    monkeypatch.setattr(query_planner, "datetime", FixedDatetime)

    validate_analysis_plan(plan, snapshot, permissions)


def test_cyclic_block_dependencies_are_rejected(plan, snapshot, permissions):
    plan = replace(
        plan,
        blocks=(
            BlockDefinition(
                "overview",
                "metric_overview",
                "指标概览",
                depends_on=("summary",),
            ),
            BlockDefinition(
                "summary",
                "ai_summary",
                "智能总结",
                depends_on=("overview",),
            ),
        ),
    )

    with pytest.raises(ValueError, match="cyclic block dependency"):
        validate_analysis_plan(plan, snapshot, permissions, today=TODAY)


def test_duplicate_block_dependency_is_rejected(plan, snapshot, permissions):
    plan = replace(
        plan,
        blocks=(
            BlockDefinition("overview", "metric_overview", "指标概览"),
            BlockDefinition(
                "summary",
                "ai_summary",
                "智能总结",
                depends_on=("overview", "overview"),
            ),
        ),
    )

    with pytest.raises(ValueError, match="duplicate block dependency"):
        validate_analysis_plan(plan, snapshot, permissions, today=TODAY)


def test_duplicate_drill_dimensions_are_rejected(plan, snapshot, permissions):
    plan = replace(
        plan,
        variables=replace(
            plan.variables,
            drill_dimensions=(
                "ecommerce.region_name",
                "ecommerce.region_name",
            ),
        ),
    )

    with pytest.raises(ValueError, match="duplicate drill dimension"):
        validate_analysis_plan(plan, snapshot, permissions, today=TODAY)


def test_drill_depth_cannot_exceed_three(plan, snapshot, permissions):
    plan = replace(
        plan,
        max_depth=4,
        variables=replace(
            plan.variables,
            drill_dimensions=(
                "ecommerce.region_name",
                "ecommerce.category_name",
                "ecommerce.brand_name",
                "ecommerce.channel_name",
            ),
        ),
    )

    with pytest.raises(ValueError, match="invalid drill depth"):
        validate_analysis_plan(plan, snapshot, permissions, today=TODAY)


def test_empty_metric_is_rejected(plan, snapshot, permissions):
    plan = replace(plan, metric_member="")

    with pytest.raises(ValueError, match="metric is not in active semantic snapshot"):
        validate_analysis_plan(plan, snapshot, permissions, today=TODAY)


def test_data_scope_is_required(plan, snapshot, permissions):
    permissions = replace(permissions, allowed_department_ids=frozenset())

    with pytest.raises(ValueError, match="no data scope"):
        validate_analysis_plan(plan, snapshot, permissions, today=TODAY)


def test_time_dimension_must_have_time_type(plan, snapshot, permissions):
    plan = replace(plan, time_dimension="ecommerce.region_name")

    with pytest.raises(ValueError, match="invalid time dimension"):
        validate_analysis_plan(plan, snapshot, permissions, today=TODAY)


def test_non_filterable_filter_is_rejected_by_shared_metric_validation(plan, catalog):
    catalog = dict(catalog)
    catalog["ecommerce.channel_name"] = replace(
        catalog["ecommerce.channel_name"],
        filterable=False,
    )

    with pytest.raises(ValueError, match="not filterable"):
        build_period_query(plan, "current", catalog)
