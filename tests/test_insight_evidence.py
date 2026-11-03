import unittest

from app.entities.auth import AuthContext, PermissionSnapshot, QueryPrincipal
from app.entities.insight import Evidence
from app.services.insight_evidence import EvidenceRegistry, query_fingerprint


def _principal(departments=frozenset({"D002", "D001"})):
    return QueryPrincipal(
        auth=AuthContext(
            user_id="user-1",
            username="analyst",
            roles=frozenset({"analyst"}),
            token_id="token-1",
            issued_at=1,
            expires_at=2,
        ),
        permissions=PermissionSnapshot(
            policy_version=7,
            allowed_metrics=frozenset({"ecommerce.gmv"}),
            allowed_tables=frozenset({"fact_order"}),
            allowed_columns=frozenset({"fact_order.amount"}),
            allowed_department_ids=departments,
            sql_fallback_allowed=False,
        ),
    )


class EvidenceRegistryTest(unittest.TestCase):
    def test_ids_are_unique_and_parent_links_survive(self):
        registry = EvidenceRegistry()
        first = registry.bind(
            Evidence("", "metric", True, {"value": "100"}),
            query_fingerprint="query-a",
        )
        second = registry.bind(
            Evidence("", "metric", True, {"value": "80"}),
            query_fingerprint="query-b",
        )
        derived = registry.bind(
            Evidence("", "metric", True, {"change": "20"}),
            parent_evidence_ids=(first.evidence_id, second.evidence_id),
            complete=True,
        )

        self.assertEqual("ev_000001", first.evidence_id)
        self.assertEqual("ev_000002", second.evidence_id)
        self.assertEqual("ev_000003", derived.evidence_id)
        self.assertEqual(
            (first.evidence_id, second.evidence_id),
            derived.parent_evidence_ids,
        )
        self.assertEqual("query-a", first.payload["query_fingerprint"])
        self.assertTrue(derived.complete)

    def test_derived_bind_inherits_source_query_context(self):
        registry = EvidenceRegistry()
        current = registry.bind(
            Evidence("", "metric", True, {"value": "100"}),
            query_fingerprint="fp-current",
            binding={
                "period": "current",
                "metric_member": "ecommerce.gmv",
                "time_dimension": "ecommerce.order_date",
                "time_range": {"start": "2026-08-01", "end": "2026-08-03"},
                "filters": [],
                "dimensions": [],
                "truncated": False,
                "metadata_release_version": "release-1",
            },
        )
        comparison = registry.bind(
            Evidence("", "metric", True, {"value": "80"}),
            query_fingerprint="fp-comparison",
            binding={
                "period": "comparison",
                "metric_member": "ecommerce.gmv",
                "time_dimension": "ecommerce.order_date",
                "time_range": {"start": "2026-07-01", "end": "2026-07-03"},
                "filters": [],
                "dimensions": [],
                "truncated": True,
                "metadata_release_version": "release-1",
            },
        )
        derived = registry.bind(
            Evidence("", "metric", True, {"change": "20"}),
            parent_evidence_ids=(current.evidence_id, comparison.evidence_id),
            binding={"period": "change", "reconciled": True, "truncated": True},
        )

        bindings = derived.payload["query_bindings"]
        self.assertEqual("ecommerce.gmv", bindings.get("metric_member"))
        self.assertEqual("ecommerce.order_date", bindings.get("time_dimension"))
        self.assertEqual("release-1", bindings.get("metadata_release_version"))
        self.assertEqual([], bindings.get("filters"))
        self.assertEqual("change", bindings.get("period"))
        self.assertTrue(bindings.get("reconciled"))
        self.assertTrue(bindings.get("truncated"))
        # 歧义字段保留在以来源键索引的集合内，comparison 不得覆盖 current
        self.assertNotIn("time_range", bindings)
        self.assertEqual(
            {
                current.evidence_id: {"start": "2026-08-01", "end": "2026-08-03"},
                comparison.evidence_id: {
                    "start": "2026-07-01",
                    "end": "2026-07-03",
                },
            },
            bindings.get("time_ranges"),
        )
        self.assertEqual(
            {
                "current": [current.evidence_id],
                "comparison": [comparison.evidence_id],
            },
            bindings.get("period_index"),
        )
        scopes = bindings["source_scopes"]
        self.assertEqual("current", scopes[current.evidence_id]["period"])
        self.assertFalse(scopes[current.evidence_id]["truncated"])
        self.assertTrue(scopes[comparison.evidence_id]["truncated"])
        self.assertEqual(
            {
                current.evidence_id: "fp-current",
                comparison.evidence_id: "fp-comparison",
            },
            derived.payload.get("query_fingerprints"),
        )
        self.assertNotIn("query_fingerprint", derived.payload)

    def test_derived_parent_contributes_chain_but_not_query_bindings(self):
        registry = EvidenceRegistry()
        first_current = registry.bind(
            Evidence("", "metric", True, {}),
            query_fingerprint="fp-l1-current",
            binding={
                "period": "current",
                "dimension_path": ["ecommerce.region_name"],
            },
        )
        first_comparison = registry.bind(
            Evidence("", "metric", True, {}),
            query_fingerprint="fp-l1-comparison",
            binding={
                "period": "comparison",
                "dimension_path": ["ecommerce.region_name"],
            },
        )
        upstream = registry.bind(
            Evidence("", "metric", True, {}),
            parent_evidence_ids=(
                first_current.evidence_id,
                first_comparison.evidence_id,
            ),
            binding={"member": {"dimension": "ecommerce.region_name", "value": "华东"}},
        )
        second_current = registry.bind(
            Evidence("", "metric", True, {}),
            query_fingerprint="fp-l2-current",
            binding={
                "period": "current",
                "dimension_path": ["ecommerce.region_name", "ecommerce.category"],
            },
        )
        second_comparison = registry.bind(
            Evidence("", "metric", True, {}),
            query_fingerprint="fp-l2-comparison",
            binding={
                "period": "comparison",
                "dimension_path": ["ecommerce.region_name", "ecommerce.category"],
            },
        )
        child = registry.bind(
            Evidence("", "metric", True, {}),
            parent_evidence_ids=(
                second_current.evidence_id,
                second_comparison.evidence_id,
                upstream.evidence_id,
            ),
            binding={
                "parent_member": {
                    "dimension": "ecommerce.region_name",
                    "value": "华东",
                }
            },
        )

        self.assertEqual(
            (
                second_current.evidence_id,
                second_comparison.evidence_id,
                upstream.evidence_id,
            ),
            child.parent_evidence_ids,
        )
        bindings = child.payload["query_bindings"]
        # 派生父级只贡献父链，其成员绑定不得并入本层来源查询上下文
        self.assertEqual(
            ["ecommerce.region_name", "ecommerce.category"],
            bindings.get("dimension_path"),
        )
        self.assertNotIn("member", bindings)
        self.assertEqual(
            {"dimension": "ecommerce.region_name", "value": "华东"},
            bindings.get("parent_member"),
        )
        self.assertEqual(
            {
                second_current.evidence_id: "fp-l2-current",
                second_comparison.evidence_id: "fp-l2-comparison",
            },
            child.payload.get("query_fingerprints"),
        )

    def test_same_period_sources_keep_all_scopes_and_fingerprints(self):
        registry = EvidenceRegistry()
        source_a = registry.bind(
            Evidence("", "metric", True, {"value": "100"}),
            query_fingerprint="fp-a",
            binding={
                "period": "current",
                "metric_member": "ecommerce.gmv",
                "time_dimension": "ecommerce.order_date",
                "time_range": {"start": "2026-08-01", "end": "2026-08-03"},
                "parent_filters": [
                    {
                        "member": "ecommerce.region_name",
                        "operator": "equals",
                        "values": ["华东"],
                    }
                ],
            },
        )
        source_b = registry.bind(
            Evidence("", "metric", True, {"value": "90"}),
            query_fingerprint="fp-b",
            binding={
                "period": "current",
                "metric_member": "ecommerce.gmv",
                "time_dimension": "ecommerce.order_date",
                "time_range": {"start": "2026-08-01", "end": "2026-08-03"},
                "parent_filters": [
                    {
                        "member": "ecommerce.region_name",
                        "operator": "equals",
                        "values": ["华北"],
                    }
                ],
            },
        )
        derived = registry.bind(
            Evidence("", "metric", True, {"change": "10"}),
            parent_evidence_ids=(source_a.evidence_id, source_b.evidence_id),
        )

        # 同期间两个来源都必须保留，不得以期间覆盖来源身份
        self.assertEqual(
            {source_a.evidence_id: "fp-a", source_b.evidence_id: "fp-b"},
            derived.payload.get("query_fingerprints"),
        )
        self.assertNotIn("current", derived.payload["query_fingerprints"])
        bindings = derived.payload["query_bindings"]
        scopes = bindings["source_scopes"]
        self.assertEqual({source_a.evidence_id, source_b.evidence_id}, set(scopes))
        self.assertEqual(
            "华东",
            scopes[source_a.evidence_id]["parent_filters"][0]["values"][0],
        )
        self.assertEqual(
            "华北",
            scopes[source_b.evidence_id]["parent_filters"][0]["values"][0],
        )
        self.assertEqual(
            {"current": [source_a.evidence_id, source_b.evidence_id]},
            bindings.get("period_index"),
        )
        self.assertEqual(
            {
                source_a.evidence_id: {"start": "2026-08-01", "end": "2026-08-03"},
                source_b.evidence_id: {"start": "2026-08-01", "end": "2026-08-03"},
            },
            bindings.get("time_ranges"),
        )
        # 一致字段提升顶层，歧义字段只保留在来源集合内
        self.assertEqual("ecommerce.gmv", bindings.get("metric_member"))
        self.assertNotIn("parent_filters", bindings)

    def test_same_period_sources_with_distinct_dimension_paths(self):
        registry = EvidenceRegistry()
        region = registry.bind(
            Evidence("", "metric", True, {}),
            query_fingerprint="fp-region",
            binding={
                "period": "current",
                "dimension_path": ["ecommerce.region_name"],
                "parent_filters": [],
            },
        )
        category = registry.bind(
            Evidence("", "metric", True, {}),
            query_fingerprint="fp-category",
            binding={
                "period": "current",
                "dimension_path": ["ecommerce.region_name", "ecommerce.category"],
                "parent_filters": [
                    {
                        "member": "ecommerce.region_name",
                        "operator": "equals",
                        "values": ["华东"],
                    }
                ],
            },
        )
        derived = registry.bind(
            Evidence("", "metric", True, {}),
            parent_evidence_ids=(region.evidence_id, category.evidence_id),
        )

        self.assertEqual(
            {region.evidence_id: "fp-region", category.evidence_id: "fp-category"},
            derived.payload.get("query_fingerprints"),
        )
        bindings = derived.payload["query_bindings"]
        scopes = bindings["source_scopes"]
        self.assertEqual(
            ["ecommerce.region_name"],
            scopes[region.evidence_id]["dimension_path"],
        )
        self.assertEqual(
            ["ecommerce.region_name", "ecommerce.category"],
            scopes[category.evidence_id]["dimension_path"],
        )
        # 两个来源 dimension_path 不一致，不得提升到顶层造成误读
        self.assertNotIn("dimension_path", bindings)
        self.assertEqual(
            {"current": [region.evidence_id, category.evidence_id]},
            bindings.get("period_index"),
        )

    def test_period_index_groups_same_period_sources_without_overwrite(self):
        registry = EvidenceRegistry()
        current_a = registry.bind(
            Evidence("", "metric", True, {}),
            query_fingerprint="fp-a",
            binding={"period": "current", "parent_filters": [{"member": "a"}]},
        )
        current_b = registry.bind(
            Evidence("", "metric", True, {}),
            query_fingerprint="fp-b",
            binding={"period": "current", "parent_filters": [{"member": "b"}]},
        )
        comparison = registry.bind(
            Evidence("", "metric", True, {}),
            query_fingerprint="fp-c",
            binding={"period": "comparison", "parent_filters": [{"member": "a"}]},
        )
        derived = registry.bind(
            Evidence("", "metric", True, {}),
            parent_evidence_ids=(
                current_a.evidence_id,
                current_b.evidence_id,
                comparison.evidence_id,
            ),
        )

        fingerprints = derived.payload["query_fingerprints"]
        self.assertEqual(3, len(fingerprints))
        bindings = derived.payload["query_bindings"]
        self.assertEqual(
            {
                "current": [current_a.evidence_id, current_b.evidence_id],
                "comparison": [comparison.evidence_id],
            },
            bindings.get("period_index"),
        )
        # current/comparison 便捷读取：经期间索引定位来源键，再取绑定与指纹
        comparison_key = bindings["period_index"]["comparison"][0]
        self.assertEqual("fp-c", fingerprints[comparison_key])
        self.assertEqual(
            [{"member": "a"}],
            bindings["source_scopes"][comparison_key]["parent_filters"],
        )

    def test_fingerprint_normalizes_permission_sets_and_query_json(self):
        query = {
            "measures": ["ecommerce.gmv"],
            "filters": [
                {
                    "member": "ecommerce.region_name",
                    "operator": "equals",
                    "values": ["华东"],
                }
            ],
        }
        left = query_fingerprint(query, _principal(), "release-1")
        reordered = dict(reversed(list(query.items())))
        right = query_fingerprint(
            reordered,
            _principal(frozenset({"D001", "D002"})),
            "release-1",
        )
        self.assertEqual(left, right)
        self.assertNotEqual(left, query_fingerprint(query, _principal(), "release-2"))


if __name__ == "__main__":
    unittest.main()
