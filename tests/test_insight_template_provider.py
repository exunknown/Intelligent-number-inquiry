import unittest
from dataclasses import replace

from app.core.query_errors import QueryExecutionError
from app.entities.auth import PermissionSnapshot
from app.entities.insight import AnalysisBlock, ReportVariables
from app.entities.insight_report import CompletedInsightReport, InsightReportRequest
from app.entities.metric_query import AbsoluteTimeRange
from app.entities.semantic_model import (
    SemanticDimensionDefinition,
    SemanticMeasureDefinition,
    SemanticMember,
    SemanticModelSnapshot,
)
from app.services.insight_template_provider import BuiltinInsightTemplateProvider


def _member(name, member_type, data_type, source_column_id):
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
            SemanticMeasureDefinition("SUM(amount)", "sum") if is_measure else None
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


def _snapshot(members=None):
    return SemanticModelSnapshot(
        release_version="release-1",
        cubes=(),
        joins=(),
        members=tuple(members if members is not None else _default_members()),
    )


def _default_members():
    return (
        _member("ecommerce.gmv", "measure", "number", "fact_order.amount"),
        _member(
            "ecommerce.order_date",
            "time_dimension",
            "time",
            "fact_order.order_date",
        ),
        _member(
            "ecommerce.region_name",
            "dimension",
            "string",
            "dim_region.region_name",
        ),
        _member(
            "ecommerce.category",
            "dimension",
            "string",
            "dim_product.category",
        ),
        _member(
            "ecommerce.brand",
            "dimension",
            "string",
            "dim_product.brand",
        ),
    )


class InsightTemplateProviderTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.provider = BuiltinInsightTemplateProvider()
        self.snapshot = _snapshot()
        self.permissions = PermissionSnapshot(
            policy_version=1,
            allowed_metrics=frozenset({"ecommerce.gmv"}),
            allowed_tables=frozenset(),
            allowed_columns=frozenset(
                member.source_column_id for member in self.snapshot.members
            ),
            allowed_department_ids=frozenset({"D001"}),
            sql_fallback_allowed=False,
        )
        self.variables = ReportVariables(
            current_period=AbsoluteTimeRange("2026-08-01", "2026-08-31"),
            comparison_period=AbsoluteTimeRange("2026-07-01", "2026-07-31"),
        )
        self.request = InsightReportRequest(
            metric_member="ecommerce.gmv",
            template_id="builtin.gmv.monthly",
            variables=self.variables,
            save_report=False,
        )

    async def test_builtin_gmv_template_generates_expected_blocks(self):
        plan = await self.provider.resolve(
            self.request,
            self.snapshot,
            self.permissions,
        )

        self.assertEqual(
            [
                "metric_overview",
                "trend",
                "change_contribution",
                "drilldown",
                "knowledge_graph_context",
                "ai_summary",
            ],
            [block.block_type for block in plan.blocks],
        )

    async def test_builtin_template_uses_governed_path_and_identity(self):
        plan = await self.provider.resolve(
            self.request,
            self.snapshot,
            self.permissions,
        )

        self.assertEqual("ecommerce.gmv", plan.metric_member)
        self.assertEqual("ecommerce.order_date", plan.time_dimension)
        self.assertEqual("day", plan.trend_granularity)
        self.assertEqual(
            (
                "ecommerce.region_name",
                "ecommerce.category",
                "ecommerce.brand",
            ),
            plan.variables.drill_dimensions,
        )
        self.assertEqual("builtin.gmv.monthly", plan.template_id)
        self.assertEqual(1, plan.template_version)
        self.assertIsNone(plan.template_version_id)

    async def test_generic_template_without_dimension_skips_attribution(self):
        request = InsightReportRequest(
            "ecommerce.gmv",
            None,
            self.variables,
            False,
        )

        plan = await self.provider.resolve(
            request,
            self.snapshot,
            self.permissions,
        )

        self.assertEqual(
            ["metric_overview", "trend", "ai_summary"],
            [block.block_type for block in plan.blocks],
        )
        self.assertEqual("ecommerce.order_date", plan.time_dimension)
        self.assertIsNone(plan.template_id)
        self.assertIsNone(plan.template_version)

    async def test_generic_template_uses_explicit_dimensions(self):
        variables = replace(
            self.variables,
            drill_dimensions=("ecommerce.category",),
        )
        request = InsightReportRequest("ecommerce.gmv", None, variables, False)

        plan = await self.provider.resolve(
            request,
            self.snapshot,
            self.permissions,
        )

        self.assertEqual(("ecommerce.category",), plan.variables.drill_dimensions)
        self.assertIn(
            "change_contribution",
            [block.block_type for block in plan.blocks],
        )
        self.assertIn("drilldown", [block.block_type for block in plan.blocks])

    async def test_save_flag_does_not_change_analysis_plan(self):
        without_save = await self.provider.resolve(
            self.request,
            self.snapshot,
            self.permissions,
        )
        with_save = await self.provider.resolve(
            replace(self.request, save_report=True),
            self.snapshot,
            self.permissions,
        )

        self.assertEqual(without_save, with_save)

    async def test_builtin_template_rejects_different_drill_path(self):
        request = replace(
            self.request,
            variables=replace(
                self.variables,
                drill_dimensions=("ecommerce.category",),
            ),
        )

        with self.assertRaises(QueryExecutionError) as raised:
            await self.provider.resolve(request, self.snapshot, self.permissions)

        self.assertEqual("insight_drill_path_locked", raised.exception.code)

    async def test_builtin_template_accepts_matching_drill_path(self):
        path = (
            "ecommerce.region_name",
            "ecommerce.category",
            "ecommerce.brand",
        )
        request = replace(
            self.request,
            variables=replace(self.variables, drill_dimensions=path),
        )

        plan = await self.provider.resolve(request, self.snapshot, self.permissions)

        self.assertEqual(path, plan.variables.drill_dimensions)

    async def test_template_metric_mismatch_is_rejected(self):
        request = replace(self.request, metric_member="ecommerce.order_count")

        with self.assertRaises(QueryExecutionError) as raised:
            await self.provider.resolve(request, self.snapshot, self.permissions)

        self.assertEqual("insight_template_metric_mismatch", raised.exception.code)

    async def test_unknown_template_is_rejected(self):
        request = replace(self.request, template_id="builtin.unknown")

        with self.assertRaises(QueryExecutionError) as raised:
            await self.provider.resolve(request, self.snapshot, self.permissions)

        self.assertEqual("insight_template_not_found", raised.exception.code)

    async def test_generic_template_requires_exactly_one_time_dimension(self):
        second_time = _member(
            "ecommerce.ship_date",
            "time_dimension",
            "time",
            "fact_order.ship_date",
        )
        request = InsightReportRequest("ecommerce.gmv", None, self.variables, False)
        cases = {
            "missing": (
                _snapshot(
                    tuple(
                        member
                        for member in self.snapshot.members
                        if member.member_type != "time_dimension"
                    )
                ),
                self.permissions,
            ),
            "multiple": (
                _snapshot((*self.snapshot.members, second_time)),
                replace(
                    self.permissions,
                    allowed_columns=self.permissions.allowed_columns
                    | {"fact_order.ship_date"},
                ),
            ),
        }

        for case, (snapshot, permissions) in cases.items():
            with self.subTest(case=case):
                with self.assertRaises(QueryExecutionError) as raised:
                    await self.provider.resolve(
                        request,
                        snapshot,
                        permissions,
                    )
                self.assertEqual(
                    "insight_time_dimension_required",
                    raised.exception.code,
                )

    async def test_generic_time_dimension_selection_respects_permissions(self):
        second_time = _member(
            "ecommerce.ship_date",
            "time_dimension",
            "time",
            "fact_order.ship_date",
        )
        snapshot = _snapshot((*self.snapshot.members, second_time))
        request = InsightReportRequest("ecommerce.gmv", None, self.variables, False)

        plan = await self.provider.resolve(request, snapshot, self.permissions)

        self.assertEqual("ecommerce.order_date", plan.time_dimension)

    async def test_provider_revalidates_template_dimension_permissions(self):
        permissions = replace(
            self.permissions,
            allowed_columns=self.permissions.allowed_columns - {"dim_product.brand"},
        )

        with self.assertRaisesRegex(ValueError, "dimension is not permitted"):
            await self.provider.resolve(
                self.request,
                self.snapshot,
                permissions,
            )

    async def test_blocks_depend_only_on_required_evidence(self):
        plan = await self.provider.resolve(
            self.request,
            self.snapshot,
            self.permissions,
        )
        blocks = {block.block_type: block for block in plan.blocks}

        self.assertEqual((), blocks["metric_overview"].depends_on)
        self.assertEqual((), blocks["trend"].depends_on)
        self.assertEqual(("overview",), blocks["change_contribution"].depends_on)
        self.assertEqual(
            ("change_contribution",),
            blocks["drilldown"].depends_on,
        )
        self.assertEqual((), blocks["knowledge_graph_context"].depends_on)
        self.assertEqual(
            (
                "overview",
                "trend",
                "change_contribution",
                "drilldown",
                "knowledge_graph",
            ),
            blocks["ai_summary"].depends_on,
        )


class InsightReportEntitiesTest(unittest.TestCase):
    def test_completed_report_retains_provenance_and_blocks(self):
        variables = ReportVariables(
            current_period=AbsoluteTimeRange("2026-08-01", "2026-08-31"),
            comparison_period=AbsoluteTimeRange("2026-07-01", "2026-07-31"),
        )
        block = AnalysisBlock(
            block_id="overview",
            block_type="metric_overview",
            title="指标概览",
            status="success",
            data={"current": "100"},
        )

        report = CompletedInsightReport(
            request_id="request-1",
            owner_user_id="user-1",
            metric_member="ecommerce.gmv",
            template_version_id=None,
            variables=variables,
            allowed_department_ids=("D001",),
            policy_version=1,
            metadata_release_version="release-1",
            graph_snapshot_version=None,
            status="completed",
            warnings=(),
            blocks=(block,),
        )

        self.assertEqual("request-1", report.request_id)
        self.assertEqual("release-1", report.metadata_release_version)
        self.assertEqual((block,), report.blocks)


if __name__ == "__main__":
    unittest.main()
