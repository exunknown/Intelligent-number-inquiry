import unittest
from types import SimpleNamespace

from app.agent.nodes.recall_knowledge_graph import recall_knowledge_graph
from app.entities.auth import PermissionSnapshot
from app.entities.cube_member import CubeMember


def _measure():
    return CubeMember(
        name="ecommerce.gmv",
        cube_name="ecommerce",
        member_type="measure",
        data_type="number",
        title="成交金额",
        description="",
        aliases=[],
        ai_context="",
        source_column_id="fact_order.amount",
        filterable=False,
    )


class _Repository:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    async def expand_paths(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return [], [], []


class RecallKnowledgeGraphTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.permissions = PermissionSnapshot(
            policy_version=1,
            allowed_metrics=frozenset({"ecommerce.gmv"}),
            allowed_tables=frozenset({"fact_order"}),
            allowed_columns=frozenset({"fact_order.amount"}),
            allowed_department_ids=frozenset({"D001"}),
            sql_fallback_allowed=False,
        )
        self.config = {
            "enabled": True,
            "max_hops": 2,
            "max_nodes": 80,
            "max_paths": 20,
            "timeout_seconds": 0.25,
        }

    async def test_node_preserves_legacy_seed_types_and_result_shape(self):
        repository = _Repository()
        events = []
        runtime = SimpleNamespace(
            context={
                "knowledge_graph_config": self.config,
                "knowledge_graph_repository": repository,
                "business_graph_snapshot_version": "graph-1",
                "permissions": self.permissions,
            },
            stream_writer=events.append,
        )

        result = await recall_knowledge_graph(
            {
                "query": "gmv",
                "keywords": [],
                "retrieved_column_infos": [SimpleNamespace(id="fact_order.amount")],
                "retrieved_value_infos": [
                    SimpleNamespace(
                        id="value-1",
                        column_id="fact_order.amount",
                    )
                ],
                "retrieved_cube_measures": [_measure()],
                "retrieved_cube_dimensions": [],
            },
            runtime,
        )

        seed_ids = repository.calls[0]["seed_node_ids"]
        self.assertIn("column:fact_order.amount", seed_ids)
        self.assertIn("value:value-1", seed_ids)
        self.assertIn("member:measure:ecommerce:gmv", seed_ids)
        self.assertIn("cube:ecommerce", seed_ids)
        self.assertIn("metric:sales_amount", seed_ids)
        self.assertEqual("graph-1", result["business_graph_snapshot_version"])
        self.assertEqual(
            {
                "enabled": True,
                "degraded": False,
                "seed_count": len(seed_ids),
                "node_count": 0,
                "edge_count": 0,
                "path_count": 0,
            },
            result["graph_evidence_summary"],
        )
        self.assertEqual("running", events[0]["status"])
        self.assertEqual("success", events[-1]["status"])

    async def test_node_degrades_with_success_progress_on_repository_failure(self):
        repository = _Repository(error=RuntimeError("graph unavailable"))
        events = []
        runtime = SimpleNamespace(
            context={
                "knowledge_graph_config": self.config,
                "knowledge_graph_repository": repository,
                "business_graph_snapshot_version": "graph-1",
                "permissions": self.permissions,
            },
            stream_writer=events.append,
        )

        result = await recall_knowledge_graph(
            {
                "query": "gmv",
                "retrieved_cube_measures": [_measure()],
                "retrieved_cube_dimensions": [],
            },
            runtime,
        )

        self.assertEqual([], result["retrieved_graph_nodes"])
        self.assertTrue(result["graph_evidence_summary"]["degraded"])
        self.assertEqual("success", events[-1]["status"])
        self.assertIn("降级", events[-1]["message"])

    async def test_node_skips_graph_for_metric_only_intent(self):
        events = []
        runtime = SimpleNamespace(context={}, stream_writer=events.append)

        result = await recall_knowledge_graph(
            {"query_intent": "metric"},
            runtime,
        )

        self.assertTrue(result["graph_evidence_summary"]["skipped"])
        self.assertEqual(
            "query_intent_does_not_require_graph",
            result["graph_evidence_summary"]["skip_reason"],
        )
        self.assertEqual("success", events[-1]["status"])

    async def test_node_honors_disabled_config(self):
        events = []
        runtime = SimpleNamespace(
            context={"knowledge_graph_config": {"enabled": False}},
            stream_writer=events.append,
        )

        result = await recall_knowledge_graph({}, runtime)

        self.assertFalse(result["graph_evidence_summary"]["enabled"])
        self.assertEqual("success", events[-1]["status"])


if __name__ == "__main__":
    unittest.main()
