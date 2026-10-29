import unittest

from app.entities.insight import Evidence, InsightClaim
from app.services.insight_claim_validator import _number_literals, validate_claims


def _evidence(
    evidence_id="metric-evidence",
    *,
    source="metric",
    verified=True,
    number_literals=(),
):
    return Evidence(
        evidence_id=evidence_id,
        source=source,
        verified=verified,
        payload={"number_literals": set(number_literals)},
    )


class InsightClaimValidatorTest(unittest.TestCase):
    def test_unknown_number_and_wrong_period_are_rejected(self):
        claims = [
            InsightClaim("GMV下降20%。", "attribution", ("metric-evidence",)),
            InsightClaim("8月GMV为100。", "trend", ("metric-evidence",)),
            InsightClaim("竞对促销导致下降。", "context", ("graph-evidence",)),
        ]
        evidence = {
            "metric-evidence": _evidence(number_literals={"100", "-20", "9月"}),
            "graph-evidence": _evidence(
                "graph-evidence",
                source="knowledge_graph",
                verified=False,
            ),
        }

        self.assertEqual((), validate_claims(claims, evidence))

    def test_limitation_does_not_require_numeric_evidence(self):
        claims = [InsightClaim("当前证据无法判断是否由促销引起。", "limitation", ())]

        self.assertEqual(
            tuple(claims),
            validate_claims(claims, {}),
        )

    def test_valid_metric_claims_use_verified_display_literals(self):
        evidence = {
            "metric-evidence": _evidence(
                number_literals={"100", "20%", "1,234.50万元", "9月"}
            )
        }
        claims = [
            InsightClaim(
                "9月GMV为100，下降20%。",
                "trend",
                ("metric-evidence",),
            ),
            InsightClaim(
                "华东贡献1,234.50万元。",
                "attribution",
                ("metric-evidence",),
            ),
        ]

        self.assertEqual(tuple(claims), validate_claims(claims, evidence))

    def test_number_literals_include_dates_units_decimals_and_thousands(self):
        self.assertEqual(
            {"2026年", "9月", "1,234.50万元", "-20.5%", "0.5亿"},
            _number_literals("2026年9月，GMV为1,234.50万元，环比-20.5%，单量0.5亿。"),
        )

    def test_full_dates_are_single_literals(self):
        self.assertEqual(
            {"2026-09-01", "2026年9月30日", "100"},
            _number_literals("2026-09-01至2026年9月30日，GMV为100。"),
        )

    def test_full_date_period_must_match_evidence(self):
        evidence = {
            "metric-evidence": _evidence(
                number_literals={"2026-09-01", "2026年9月30日", "100"}
            )
        }
        iso = InsightClaim(
            "2026-09-01的GMV为100。",
            "trend",
            ("metric-evidence",),
        )
        chinese = InsightClaim(
            "2026年9月30日的GMV为100。",
            "trend",
            ("metric-evidence",),
        )
        wrong_period = InsightClaim(
            "2026-09-02的GMV为100。",
            "trend",
            ("metric-evidence",),
        )

        self.assertEqual(
            (iso, chinese),
            validate_claims([iso, chinese, wrong_period], evidence),
        )

    def test_unknown_evidence_and_empty_refs_are_rejected(self):
        claims = [
            InsightClaim("GMV为100。", "trend", ("missing",)),
            InsightClaim("GMV为100。", "trend", ()),
        ]
        evidence = {"metric-evidence": _evidence(number_literals={"100"})}

        self.assertEqual((), validate_claims(claims, evidence))

    def test_graph_numbers_cannot_support_numeric_attribution(self):
        claim = InsightClaim(
            "GMV下降20%。",
            "attribution",
            ("graph-evidence",),
        )
        evidence = {
            "graph-evidence": _evidence(
                "graph-evidence",
                source="knowledge_graph",
                verified=False,
                number_literals={"20%"},
            )
        }

        self.assertEqual((), validate_claims([claim], evidence))

    def test_unverified_metric_cannot_support_trend(self):
        claim = InsightClaim("GMV为100。", "trend", ("metric-evidence",))
        evidence = {
            "metric-evidence": _evidence(
                verified=False,
                number_literals={"100"},
            )
        }

        self.assertEqual((), validate_claims([claim], evidence))

    def test_context_rejects_causality_but_allows_relation_wording(self):
        evidence = {
            "graph-evidence": _evidence(
                "graph-evidence",
                source="knowledge_graph",
                verified=False,
            )
        }
        causal = InsightClaim(
            "促销活动导致GMV下降。",
            "context",
            ("graph-evidence",),
        )
        related = InsightClaim(
            "促销活动与GMV相关。",
            "context",
            ("graph-evidence",),
        )
        concentrated = InsightClaim(
            "下降集中在华东地区。",
            "context",
            ("graph-evidence",),
        )

        self.assertEqual(
            (related, concentrated),
            validate_claims([causal, related, concentrated], evidence),
        )

    def test_context_cannot_introduce_unknown_number(self):
        claim = InsightClaim(
            "促销活动期间GMV下降20%。",
            "context",
            ("graph-evidence",),
        )
        evidence = {
            "graph-evidence": _evidence(
                "graph-evidence",
                source="knowledge_graph",
                verified=False,
            )
        }

        self.assertEqual((), validate_claims([claim], evidence))

    def test_context_rejects_explicit_causal_patterns(self):
        evidence = {
            "graph-evidence": _evidence(
                "graph-evidence",
                source="knowledge_graph",
                verified=False,
            )
        }
        texts = (
            "促销造成GMV下降。",
            "GMV下降是由于促销。",
            "促销引起GMV下降。",
            "促销使得GMV下降。",
            "促销是GMV下降的原因。",
        )

        for text in texts:
            with self.subTest(text=text):
                claim = InsightClaim(text, "context", ("graph-evidence",))
                self.assertEqual((), validate_claims([claim], evidence))

    def test_unknown_claim_type_is_rejected(self):
        claim = InsightClaim("GMV为100。", "forecast", ("metric-evidence",))
        evidence = {"metric-evidence": _evidence(number_literals={"100"})}

        self.assertEqual((), validate_claims([claim], evidence))


if __name__ == "__main__":
    unittest.main()
