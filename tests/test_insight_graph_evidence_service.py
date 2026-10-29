import unittest
from dataclasses import replace

from app.entities.auth import PermissionSnapshot
from app.entities.cube_member import CubeMember
from app.entities.knowledge_graph import (
    KnowledgeGraphEdge,
    KnowledgeGraphNode,
    KnowledgeGraphPath,
)
from app.services.insight_graph_evidence_service import InsightGraphEvidenceService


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


def _permissions():
    return PermissionSnapshot(
        policy_version=1,
        allowed_metrics=frozenset({"ecommerce.gmv"}),
        allowed_tables=frozenset({"allowed_table"}),
        allowed_columns=frozenset({"dim_region.region_name"}),
        allowed_department_ids=frozenset({"D001"}),
        sql_fallback_allowed=False,
    )


def _node(node_id, node_type, payload=None, release_version="graph-1"):
    return KnowledgeGraphNode(
        node_id=node_id,
        node_type=node_type,
        title=node_id,
        description="",
        payload=payload or {},
        source="test",
        confidence=1.0,
        release_version=release_version,
    )


def _edge(
    edge_id,
    source_node_id,
    target_node_id,
    edge_type="MEMBER_IN_CUBE",
    evidence=None,
):
    return KnowledgeGraphEdge(
        edge_id=edge_id,
        source_node_id=source_node_id,
        target_node_id=target_node_id,
        edge_type=edge_type,
        weight=1.0,
        evidence=evidence or {},
        source="test",
        release_version="graph-1",
    )


class _Repository:
    def __init__(self, result=None, error=None):
        self.result = result or ([], [], [])
        self.error = error
        self.calls = []

    async def expand_paths(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.result


class InsightGraphEvidenceServiceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = {
            "enabled": True,
            "max_hops": 2,
            "max_nodes": 80,
            "max_paths": 20,
            "timeout_seconds": 0.25,
        }
        self.permissions = _permissions()

    async def test_graph_evidence_never_marks_itself_verified(self):
        repository = _Repository()
        service = InsightGraphEvidenceService(repository, self.config)

        evidence = await service.recall_for_members(
            members=[_measure()],
            release_version="graph-1",
            permissions=self.permissions,
        )

        self.assertEqual("knowledge_graph", evidence.source)
        self.assertFalse(evidence.verified)
        self.assertEqual("graph-1", evidence.graph_snapshot_version)
        self.assertEqual(
            [
                "member:measure:ecommerce:gmv",
                "cube:ecommerce",
                "column:fact_order.amount",
            ],
            repository.calls[0]["seed_node_ids"],
        )
        self.assertEqual("graph-1", repository.calls[0]["release_version"])
        self.assertEqual(2, repository.calls[0]["max_hops"])
        self.assertEqual(80, repository.calls[0]["max_nodes"])
        self.assertEqual(20, repository.calls[0]["max_paths"])
        self.assertFalse(evidence.payload["degraded"])

    async def test_graph_failure_returns_partial_evidence(self):
        repository = _Repository(error=RuntimeError("graph unavailable"))
        service = InsightGraphEvidenceService(repository, self.config)

        evidence = await service.recall_for_members(
            members=[_measure()],
            release_version="graph-1",
            permissions=self.permissions,
        )

        self.assertEqual(
            {
                "degraded": True,
                "nodes": [],
                "edges": [],
                "paths": [],
            },
            evidence.payload,
        )
        self.assertFalse(evidence.verified)

    async def test_permission_projection_filters_nodes_edges_and_paths(self):
        member = _node(
            "member:measure:ecommerce:gmv",
            "semantic_member",
            {
                "member_type": "measure",
                "member_name": "gmv",
                "cube_name": "ecommerce",
            },
        )
        secret_member = _node(
            "member:measure:ecommerce:secret",
            "semantic_member",
            {
                "member_type": "measure",
                "member_name": "secret",
                "cube_name": "ecommerce",
            },
        )
        cube = _node("cube:allowed", "cube", {"table": "allowed_table"})
        allowed_table = _node("table:allowed_table", "table")
        secret_table = _node("table:secret", "table")
        allowed_column = _node("column:dim_region.region_name", "column")
        secret_column = _node("column:secret", "column")
        allowed_value = _node(
            "value:allowed",
            "value",
            {"column_id": "dim_region.region_name"},
        )
        business_metric = _node(
            "metric:sales_amount",
            "metric",
            {"business_key": "gmv"},
        )
        secret_product = _node("product:secret", "product")
        nodes = [
            member,
            secret_member,
            cube,
            allowed_table,
            secret_table,
            allowed_column,
            secret_column,
            allowed_value,
            business_metric,
            secret_product,
        ]
        edges = [
            _edge("edge-1", member.node_id, cube.node_id),
            _edge(
                "edge-2",
                member.node_id,
                secret_member.node_id,
                "METRIC_EQUIVALENT_TO",
            ),
            _edge(
                "edge-3",
                cube.node_id,
                allowed_table.node_id,
                "CUBE_ON_TABLE",
            ),
            _edge(
                "edge-4",
                allowed_column.node_id,
                allowed_value.node_id,
                "VALUE_BELONGS_TO_COLUMN",
            ),
            _edge(
                "edge-5",
                business_metric.node_id,
                secret_product.node_id,
                "METRIC_MEASURES_OBJECT",
            ),
            _edge(
                "edge-6",
                secret_column.node_id,
                secret_table.node_id,
                "COLUMN_BELONGS_TO_TABLE",
            ),
        ]
        allowed_path = KnowledgeGraphPath(
            node_ids=(member.node_id, cube.node_id, allowed_table.node_id),
            edge_ids=("edge-1", "edge-3"),
            score=1.0,
        )
        secret_path = KnowledgeGraphPath(
            node_ids=(member.node_id, secret_member.node_id),
            edge_ids=("edge-2",),
            score=0.5,
        )
        repository = _Repository((nodes, edges, [allowed_path, secret_path]))
        service = InsightGraphEvidenceService(repository, self.config)

        evidence = await service.recall_for_members(
            members=[_measure()],
            release_version="graph-1",
            permissions=self.permissions,
        )

        self.assertEqual(
            {
                member.node_id,
                cube.node_id,
                allowed_table.node_id,
                allowed_column.node_id,
                allowed_value.node_id,
                business_metric.node_id,
            },
            {node.node_id for node in evidence.payload["nodes"]},
        )
        self.assertEqual(
            {"edge-1", "edge-3", "edge-4"},
            {edge.edge_id for edge in evidence.payload["edges"]},
        )
        self.assertEqual([allowed_path], evidence.payload["paths"])

    async def test_projection_redacts_sensitive_node_and_edge_payloads(self):
        member = _node(
            "member:measure:ecommerce:gmv",
            "semantic_member",
            {
                "member_type": "measure",
                "member_name": "gmv",
                "cube_name": "ecommerce",
                "sql": "secret",
                "nested": {"token": "secret", "safe": 1},
            },
        )
        cube = _node("cube:allowed", "cube", {"table": "allowed_table"})
        edge = _edge(
            "edge-1",
            member.node_id,
            cube.node_id,
            evidence={
                "rows": [{"secret": True}],
                "nested": {"password": "secret", "safe": "visible"},
            },
        )
        repository = _Repository(([member, cube], [edge], []))
        service = InsightGraphEvidenceService(repository, self.config)

        evidence = await service.recall_for_members(
            members=[_measure()],
            release_version="graph-1",
            permissions=self.permissions,
        )

        projected_member = evidence.payload["nodes"][0]
        self.assertNotIn("sql", projected_member.payload)
        self.assertEqual({"safe": 1}, projected_member.payload["nested"])
        projected_edge = evidence.payload["edges"][0]
        self.assertNotIn("rows", projected_edge.evidence)
        self.assertEqual(
            {"safe": "visible"},
            projected_edge.evidence["nested"],
        )

    async def test_disabled_graph_returns_empty_evidence_without_calling_repository(
        self,
    ):
        repository = _Repository()
        service = InsightGraphEvidenceService(
            repository,
            {**self.config, "enabled": False},
        )

        evidence = await service.recall_for_members(
            members=[_measure()],
            release_version="graph-1",
            permissions=self.permissions,
        )

        self.assertEqual([], repository.calls)
        self.assertEqual(
            {
                "degraded": False,
                "nodes": [],
                "edges": [],
                "paths": [],
            },
            evidence.payload,
        )


class InsightGraphMetricPermissionTest(unittest.IsolatedAsyncioTestCase):
    async def test_fact_scope_does_not_authorize_unlisted_business_metric(self):
        allowed_metric = _node(
            "metric:sales_amount",
            "metric",
            {"business_key": "gmv"},
        )
        unlisted_metric = _node(
            "metric:order_count",
            "metric",
            {"business_key": "order_count"},
        )
        product = _node("product:allowed", "product")
        edge = _edge(
            "edge-1",
            unlisted_metric.node_id,
            product.node_id,
            "METRIC_MEASURES_OBJECT",
        )
        path = KnowledgeGraphPath(
            node_ids=(unlisted_metric.node_id, product.node_id),
            edge_ids=("edge-1",),
            score=1.0,
        )
        repository = _Repository(
            ([allowed_metric, unlisted_metric, product], [edge], [path])
        )
        service = InsightGraphEvidenceService(
            repository,
            {
                "enabled": True,
                "max_hops": 2,
                "max_nodes": 80,
                "max_paths": 20,
                "timeout_seconds": 0.25,
            },
        )
        permissions = replace(
            _permissions(),
            allowed_tables=frozenset({"fact_order"}),
            allowed_columns=frozenset({"fact_order.amount"}),
        )

        evidence = await service.recall_for_members(
            members=[_measure()],
            release_version="graph-1",
            permissions=permissions,
        )

        self.assertEqual(
            {allowed_metric.node_id, product.node_id},
            {node.node_id for node in evidence.payload["nodes"]},
        )
        self.assertEqual([], evidence.payload["edges"])
        self.assertEqual([], evidence.payload["paths"])


if __name__ == "__main__":
    unittest.main()
