import unittest

from app.entities.insight import BlockDefinition
from app.services.insight_plan_scheduler import topological_block_order


class PlanSchedulerTest(unittest.TestCase):
    def test_dependencies_control_execution_and_display_order_is_stable(self):
        blocks = (
            BlockDefinition(
                "summary",
                "ai_summary",
                "总结",
                ("overview",),
                display_order=2,
            ),
            BlockDefinition(
                "overview",
                "metric_overview",
                "概览",
                display_order=1,
            ),
            BlockDefinition(
                "graph",
                "knowledge_graph_context",
                "图谱",
                display_order=0,
            ),
        )

        self.assertEqual(
            ("graph", "overview", "summary"),
            tuple(item.block_id for item in topological_block_order(blocks)),
        )

    def test_default_order_uses_template_index_without_bypassing_dependencies(self):
        blocks = (
            BlockDefinition("child", "trend", "子块", ("parent",)),
            BlockDefinition("independent", "static_text", "独立块"),
            BlockDefinition("parent", "metric_overview", "父块"),
        )

        self.assertEqual(
            ("independent", "parent", "child"),
            tuple(item.block_id for item in topological_block_order(blocks)),
        )

    def test_invalid_ids_and_dependencies_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "duplicate block id"):
            topological_block_order(
                (
                    BlockDefinition("a", "trend", "A"),
                    BlockDefinition("a", "trend", "A2"),
                )
            )
        with self.assertRaisesRegex(ValueError, "unknown block dependency"):
            topological_block_order((BlockDefinition("a", "trend", "A", ("missing",)),))
        with self.assertRaisesRegex(ValueError, "duplicate block dependency"):
            topological_block_order(
                (
                    BlockDefinition("a", "trend", "A"),
                    BlockDefinition("b", "trend", "B", ("a", "a")),
                )
            )

    def test_cycle_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "cyclic block dependency"):
            topological_block_order(
                (
                    BlockDefinition("a", "trend", "A", ("b",)),
                    BlockDefinition("b", "trend", "B", ("a",)),
                )
            )


if __name__ == "__main__":
    unittest.main()
