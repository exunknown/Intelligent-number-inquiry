import unittest
from decimal import Decimal

from app.entities.insight import (
    AnalysisBlock,
    AnalysisPlan,
    BlockDefinition,
    InsightQueryBudget,
    ReportVariables,
)
from app.entities.metric_query import AbsoluteTimeRange


class InsightEntitiesTest(unittest.TestCase):
    def test_analysis_block_event_contains_only_public_fields(self):
        block = AnalysisBlock(
            block_id="overview",
            block_type="metric_overview",
            title="指标概览",
            status="success",
            data={"current": "100", "change": Decimal("-20")},
            evidence_refs=("evidence-1",),
            warnings=(),
        )

        self.assertEqual(
            {
                "type": "analysis_block",
                "block_id": "overview",
                "block_type": "metric_overview",
                "title": "指标概览",
                "status": "success",
                "data": {"current": "100", "change": "-20"},
                "evidence_refs": ["evidence-1"],
                "warnings": [],
            },
            block.to_event(),
        )

    def test_analysis_plan_keeps_template_identity(self):
        plan = AnalysisPlan(
            metric_member="ecommerce.gmv",
            time_dimension="ecommerce.order_date",
            variables=ReportVariables(
                current_period=AbsoluteTimeRange("2026-09-01", "2026-09-30"),
                comparison_period=AbsoluteTimeRange("2026-08-01", "2026-08-31"),
            ),
            trend_granularity="month",
            blocks=(
                BlockDefinition(
                    block_id="overview",
                    block_type="metric_overview",
                    title="指标概览",
                ),
            ),
            template_id="gmv-monthly",
            template_version=3,
            template_version_id="version-3",
        )

        self.assertEqual("gmv-monthly", plan.template_id)
        self.assertEqual(3, plan.template_version)
        self.assertEqual("version-3", plan.template_version_id)

    def test_shared_budget_rejects_query_and_member_overflow(self):
        budget = InsightQueryBudget(max_queries=1, max_members=10)
        budget.consume_query()
        budget.consume_members(4)

        with self.assertRaisesRegex(ValueError, "query budget exhausted"):
            budget.consume_query()
        with self.assertRaisesRegex(ValueError, "member budget exhausted"):
            budget.consume_members(7)
        with self.assertRaisesRegex(ValueError, "must not be negative"):
            budget.consume_members(-1)

        self.assertEqual(1, budget.queries)
        self.assertEqual(4, budget.members)


if __name__ == "__main__":
    unittest.main()
