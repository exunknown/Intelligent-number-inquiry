import unittest
from decimal import Decimal

from app.entities.insight import Evidence
from app.services.insight_fact_registry import (
    FactRegistry,
    evidence_period_sources,
    percentage_display,
)


class InsightFactRegistryTest(unittest.TestCase):
    def test_ids_are_report_local_sequences(self):
        registry = FactRegistry()
        values = {
            "evidence_id": "ev_000001",
            "metric_member": "ecommerce.gmv",
            "value_kind": "current",
            "value": "100",
            "display_literals": ("100",),
            "period": {"label": "2026-09"},
            "filters": (),
            "dimension_path": (),
            "member": None,
        }

        first = registry.register(**values)
        second = registry.register(**values)

        self.assertEqual("fact_000001", first.fact_id)
        self.assertEqual("fact_000002", second.fact_id)
        self.assertEqual((), first.source_fact_ids)
        self.assertIs(first, registry[first.fact_id])

    def test_period_sources_keep_all_same_period_source_ids(self):
        derived = Evidence(
            evidence_id="ev_000003",
            source="metric",
            verified=True,
            payload={
                "query_bindings": {
                    "period_index": {"current": ["ev_000001", "ev_000002"]},
                    "source_scopes": {
                        "ev_000001": {
                            "period": "current",
                            "parent_filters": [{"values": ["华东"]}],
                        },
                        "ev_000002": {
                            "period": "current",
                            "parent_filters": [{"values": ["华北"]}],
                        },
                    },
                },
                "query_fingerprints": {
                    "ev_000001": "fingerprint-a",
                    "ev_000002": "fingerprint-b",
                },
            },
        )

        sources = evidence_period_sources(derived, "current")

        self.assertEqual(
            ("ev_000001", "ev_000002"),
            tuple(source.evidence_id for source in sources),
        )
        self.assertEqual(
            ("fingerprint-a", "fingerprint-b"),
            tuple(source.query_fingerprint for source in sources),
        )
        self.assertEqual(
            [[{"values": ["华东"]}], [{"values": ["华北"]}]],
            [source.bindings["parent_filters"] for source in sources],
        )

    def test_percentage_display_uses_decimal_without_model_formatting(self):
        self.assertEqual("25%", percentage_display(Decimal("0.25")))
        self.assertEqual("-12.5%", percentage_display(Decimal("-0.125")))


if __name__ == "__main__":
    unittest.main()
