import unittest
from dataclasses import replace

from app.entities.insight import Evidence, InsightClaim, InsightFact
from app.services.insight_claim_validator import _number_literals, validate_claims


def _evidence(
    evidence_id="ev_000001",
    *,
    source="metric",
    verified=True,
    complete=True,
):
    return Evidence(
        evidence_id=evidence_id,
        source=source,
        verified=verified,
        payload={"raw_payload": "not-a-number-whitelist"},
        complete=complete,
    )


def _fact(
    *,
    fact_id="fact_000001",
    evidence_id="ev_000001",
    metric_member="ecommerce.gmv",
    value_kind="change",
    value="-20",
    display_literals=None,
    period=None,
    filters=(),
    dimension_path=None,
    member="华东",
):
    return InsightFact(
        fact_id=fact_id,
        evidence_id=evidence_id,
        metric_member=metric_member,
        value_kind=value_kind,
        value=value,
        display_literals=display_literals or (value,),
        period=period or {"label": "2026-09"},
        filters=filters,
        dimension_path=(
            dimension_path
            if dimension_path is not None
            else ({"member": "ecommerce.region_name", "value": member},)
            if member is not None
            else ()
        ),
        member=member,
    )


def _claim(
    *,
    text="模型原文999",
    claim_type="attribution",
    claim_form="member_decrease",
    fact_ids=("fact_000001",),
    text_template="{{fact_000001.member}}变化{{fact_000001.display}}",
    evidence_refs=("ev_000001",),
):
    return InsightClaim(
        text=text,
        claim_type=claim_type,
        evidence_refs=evidence_refs,
        claim_form=claim_form,
        fact_ids=fact_ids,
        text_template=text_template,
    )


class InsightClaimValidatorTest(unittest.TestCase):
    def test_renderer_uses_only_bound_fact_slots(self):
        fact = _fact()
        claim = _claim(
            text_template=(
                "{{fact_000001.member}}在{{fact_000001.period_label}}变化"
                "{{fact_000001.display}}（原值{{fact_000001.value}}）"
            )
        )

        valid = validate_claims(
            (claim,),
            {"ev_000001": _evidence()},
            {fact.fact_id: fact},
        )

        self.assertEqual("华东在2026-09变化-20（原值-20）", valid[0].text)
        self.assertNotIn("999", valid[0].text)

    def test_template_cannot_override_bound_metric_period_or_member(self):
        fact = _fact()
        other_member = _fact(
            fact_id="fact_000002",
            evidence_id="ev_000002",
            member="华北",
        )
        other_metric = _fact(
            fact_id="fact_000003",
            evidence_id="ev_000003",
            metric_member="ecommerce.orders",
        )
        facts = {item.fact_id: item for item in (fact, other_member, other_metric)}
        evidence = {
            "ev_000001": _evidence(),
            "ev_000002": _evidence("ev_000002"),
            "ev_000003": _evidence("ev_000003"),
        }
        templates = (
            "华北变化{{fact_000001.display}}",
            "华南变化{{fact_000001.display}}",
            "2026-10变化{{fact_000001.display}}",
            "ecommerce.orders变化{{fact_000001.display}}",
            "订单量变化{{fact_000001.display}}",
        )

        for template in templates:
            with self.subTest(template=template):
                claim = _claim(text_template=template)
                self.assertEqual((), validate_claims((claim,), evidence, facts))

    def test_change_polarity_must_match_claim_form(self):
        cases = (
            ("-20", "member_decrease", True),
            ("-20", "member_increase", False),
            ("-20", "member_flat", False),
            ("20", "member_decrease", False),
            ("20", "member_increase", True),
            ("20", "member_flat", False),
            ("0", "member_decrease", False),
            ("0", "member_increase", False),
            ("0", "member_flat", True),
        )
        for value, form, expected in cases:
            with self.subTest(value=value, form=form):
                fact = _fact(value=value)
                claim = _claim(claim_form=form)
                valid = validate_claims(
                    (claim,),
                    {"ev_000001": _evidence()},
                    {fact.fact_id: fact},
                )
                self.assertEqual(expected, bool(valid))

    def test_wording_polarity_must_match_fact_values_and_claim_form(self):
        cases = (
            ("trend", "metric_value", "current", "100", "增长", False),
            ("attribution", "structure_share", "structure_share", "0.2", "下降", False),
            ("attribution", "member_decrease", "change", "-20", "下降", True),
            ("attribution", "member_increase", "change", "20", "拉动", True),
            ("attribution", "member_flat", "change", "0", "持平", True),
            ("attribution", "member_decrease", "change", "-20", "增长", False),
            ("attribution", "member_increase", "change", "20", "下降", False),
            ("attribution", "member_flat", "change", "0", "增长", False),
            ("attribution", "change_rate", "change_rate", "-0.2", "下降", True),
            ("attribution", "change_rate", "change_rate", "-0.2", "增长", False),
            (
                "attribution",
                "net_change_share",
                "net_change_share",
                "-0.25",
                "拖累",
                True,
            ),
            (
                "attribution",
                "net_change_share",
                "net_change_share",
                "-0.25",
                "拉动",
                False,
            ),
            (
                "attribution",
                "net_change_share",
                "net_change_share",
                "-0.25",
                "增长",
                False,
            ),
            (
                "attribution",
                "net_change_share",
                "net_change_share",
                "0.25",
                "拉动",
                True,
            ),
            (
                "attribution",
                "net_change_share",
                "net_change_share",
                "0.25",
                "下降",
                False,
            ),
            ("attribution", "net_change_share", "net_change_share", "0", "持平", True),
            ("attribution", "net_change_share", "net_change_share", "0", "拖累", False),
            ("attribution", "member_increase", "change", "20", "增长下降", False),
        )
        for claim_type, form, value_kind, value, wording, expected in cases:
            with self.subTest(form=form, value=value, wording=wording):
                fact = _fact(value_kind=value_kind, value=value)
                claim = _claim(
                    claim_type=claim_type,
                    claim_form=form,
                    text_template=f"{wording}{{{{fact_000001.display}}}}",
                )
                valid = validate_claims(
                    (claim,),
                    {"ev_000001": _evidence()},
                    {fact.fact_id: fact},
                )
                self.assertEqual(expected, bool(valid))

    def test_same_number_cannot_cross_claim_form_or_value_kind(self):
        fact = _fact(value_kind="structure_share", value="-20")
        wrong_form = _claim(claim_form="member_decrease")
        wrong_kind = _claim(claim_form="structure_share")
        wrong_kind_fact = _fact(value_kind="change")

        self.assertEqual(
            (),
            validate_claims(
                (wrong_form,),
                {"ev_000001": _evidence()},
                {fact.fact_id: fact},
            ),
        )
        self.assertEqual(
            (),
            validate_claims(
                (wrong_kind,),
                {"ev_000001": _evidence()},
                {wrong_kind_fact.fact_id: wrong_kind_fact},
            ),
        )

    def test_claim_type_and_value_kind_rules_are_strict(self):
        cases = (
            ("trend", "metric_value", "current", True),
            ("trend", "metric_value", "baseline", True),
            ("trend", "metric_value", "change", False),
            ("trend", "member_decrease", "change", False),
            ("attribution", "change_rate", "change_rate", True),
            ("attribution", "change_rate", "net_change_share", False),
            ("attribution", "structure_share", "structure_share", True),
            ("attribution", "net_change_share", "net_change_share", True),
            ("attribution", "metric_value", "current", False),
        )
        for claim_type, form, value_kind, expected in cases:
            with self.subTest(form=form, value_kind=value_kind):
                fact = _fact(value_kind=value_kind, member=None)
                claim = _claim(
                    claim_type=claim_type,
                    claim_form=form,
                    text_template="{{fact_000001.display}}",
                )
                valid = validate_claims(
                    (claim,),
                    {"ev_000001": _evidence()},
                    {fact.fact_id: fact},
                )
                self.assertEqual(expected, bool(valid))

    def test_multi_fact_comparison_requires_identical_explicit_context(self):
        comparison = {
            "kind": "comparison",
            "label": "2026-08 对比 2026-07",
            "start": "2026-08-01",
            "end": "2026-08-31",
            "source_scopes": {"ev_raw_000001": {"period": "comparison"}},
            "query_fingerprints": {"ev_raw_000001": "fingerprint-a"},
        }
        current = _fact(
            value_kind="current",
            value="100",
            period=comparison,
        )
        baseline = _fact(
            fact_id="fact_000002",
            value_kind="baseline",
            value="80",
            period=comparison,
        )
        claim = _claim(
            claim_type="trend",
            claim_form="metric_value",
            fact_ids=("fact_000001", "fact_000002"),
            text_template=(
                "{{fact_000001.period_label}}：{{fact_000001.display}}"
                "对比{{fact_000002.display}}"
            ),
        )
        facts = {current.fact_id: current, baseline.fact_id: baseline}
        evidence = {"ev_000001": _evidence()}

        valid = validate_claims((claim,), evidence, facts)
        self.assertEqual("2026-08 对比 2026-07：100对比80", valid[0].text)

        rejected = (
            replace(baseline, period={"kind": "baseline", "label": "2026-07"}),
            replace(
                baseline,
                filters=(
                    {
                        "member": "ecommerce.channel",
                        "operator": "equals",
                        "values": ["线上"],
                    },
                ),
            ),
            replace(
                baseline,
                member="华北",
                dimension_path=({"member": "ecommerce.region_name", "value": "华北"},),
            ),
            replace(baseline, metric_member="ecommerce.orders"),
            replace(
                baseline,
                dimension_path=({"member": "ecommerce.category", "value": "服饰"},),
            ),
            replace(
                baseline,
                period={
                    **comparison,
                    "query_fingerprints": {"ev_raw_000001": "fingerprint-b"},
                },
            ),
        )
        for changed in rejected:
            with self.subTest(changed=changed):
                changed_facts = {
                    current.fact_id: current,
                    changed.fact_id: changed,
                }
                self.assertEqual((), validate_claims((claim,), evidence, changed_facts))

    def test_attribution_cannot_combine_different_member_slots(self):
        comparison = {
            "kind": "comparison",
            "label": "2026-08 对比 2026-07",
            "query_fingerprints": {"ev_raw_000001": "fingerprint-a"},
        }
        first = _fact(period=comparison)
        second = _fact(
            fact_id="fact_000002",
            period=comparison,
            member="华北",
            dimension_path=({"member": "ecommerce.region_name", "value": "华北"},),
        )
        claim = _claim(
            fact_ids=("fact_000001", "fact_000002"),
            text_template=(
                "{{fact_000001.member}}与{{fact_000002.member}}下降"
                "{{fact_000001.display}}"
            ),
        )

        self.assertEqual(
            (),
            validate_claims(
                (claim,),
                {"ev_000001": _evidence()},
                {first.fact_id: first, second.fact_id: second},
            ),
        )

    def test_unknown_placeholders_direct_numbers_and_braces_are_rejected(self):
        fact = _fact()
        evidence = {"ev_000001": _evidence()}
        facts = {fact.fact_id: fact}
        templates = (
            "{{fact_000001.metric_member}}",
            "{{fact_000001.period.start}}",
            "{{fact_000002.display}}",
            "{{unknown}}",
            "下降20",
            "{fact_000001.display}",
            "{{fact_000001.display}}}",
        )

        for template in templates:
            with self.subTest(template=template):
                claim = _claim(text_template=template)
                self.assertEqual((), validate_claims((claim,), evidence, facts))

    def test_missing_display_member_value_and_period_slots_are_rejected(self):
        cases = (
            (replace(_fact(), display_literals=()), "{{fact_000001.display}}"),
            (replace(_fact(), member=None), "{{fact_000001.member}}"),
            (replace(_fact(), value=None), "{{fact_000001.value}}"),
            (replace(_fact(), period={}), "{{fact_000001.period_label}}"),
        )
        for fact, template in cases:
            with self.subTest(template=template):
                claim = _claim(text_template=template)
                self.assertEqual(
                    (),
                    validate_claims(
                        (claim,),
                        {"ev_000001": _evidence()},
                        {fact.fact_id: fact},
                    ),
                )

    def test_numeric_claim_cannot_use_fact_with_missing_value(self):
        fact = _fact(
            value_kind="current",
            value=None,
            display_literals=("100",),
            member=None,
        )
        claim = _claim(
            claim_type="trend",
            claim_form="metric_value",
            text_template="{{fact_000001.display}}",
        )

        self.assertEqual(
            (),
            validate_claims(
                (claim,),
                {"ev_000001": _evidence()},
                {fact.fact_id: fact},
            ),
        )

    def test_facts_require_complete_verified_metric_evidence(self):
        cases = (
            _evidence(verified=False),
            _evidence(complete=False),
            _evidence(source="knowledge_graph", verified=False),
        )
        for item in cases:
            with self.subTest(source=item.source, complete=item.complete):
                fact = _fact()
                self.assertEqual(
                    (),
                    validate_claims(
                        (_claim(),),
                        {item.evidence_id: item},
                        {fact.fact_id: fact},
                    ),
                )

    def test_unknown_fact_evidence_and_inexact_refs_are_rejected(self):
        fact = _fact()
        evidence = {"ev_000001": _evidence()}
        claims = (
            _claim(fact_ids=("missing",)),
            _claim(evidence_refs=("missing",)),
            _claim(evidence_refs=()),
            _claim(evidence_refs=("ev_000001", "ev_000002")),
        )

        for claim in claims:
            with self.subTest(claim=claim):
                self.assertEqual(
                    (),
                    validate_claims((claim,), evidence, {fact.fact_id: fact}),
                )

    def test_graph_relation_allows_only_non_numeric_non_causal_graph_text(self):
        evidence = {"ev_000001": _evidence(source="knowledge_graph", verified=False)}
        related = _claim(
            claim_type="context",
            claim_form="graph_relation",
            fact_ids=(),
            text_template="促销活动与GMV相关。",
        )
        causal = replace(related, text_template="促销活动导致GMV下降。")
        numeric = replace(related, text_template="促销活动期间GMV下降20%。")
        ordinary_number = replace(related, text_template="图谱包含3个节点。")
        iso_date = replace(related, text_template="2026-09-01的GMV与促销相关。")
        chinese_date = replace(related, text_template="2026年9月1日的GMV与促销相关。")
        with_fact = replace(related, fact_ids=("fact_000001",))

        valid = validate_claims(
            (
                related,
                causal,
                numeric,
                ordinary_number,
                iso_date,
                chinese_date,
                with_fact,
            ),
            evidence,
            {},
        )

        self.assertEqual(1, len(valid))
        self.assertEqual("促销活动与GMV相关。", valid[0].text)

    def test_graph_relation_rejects_metric_evidence_and_other_claim_types(self):
        fact = _fact()
        metric_graph = _claim(
            claim_type="context",
            claim_form="graph_relation",
            fact_ids=(),
            text_template="GMV与订单相关。",
        )
        wrong_type = replace(metric_graph, claim_type="attribution")

        self.assertEqual(
            (),
            validate_claims(
                (metric_graph, wrong_type),
                {"ev_000001": _evidence()},
                {fact.fact_id: fact},
            ),
        )

    def test_limitations_have_no_facts_or_numbers(self):
        unsupported = _claim(
            claim_type="limitation",
            claim_form="unsupported_cause",
            fact_ids=(),
            evidence_refs=(),
            text_template="当前证据无法判断促销是否造成下降。",
        )
        incomplete = replace(
            unsupported,
            claim_form="incomplete_data",
            text_template="当前数据不完整。",
        )
        numeric = replace(unsupported, text_template="当前数据缺失20%。")
        ordinary_number = replace(unsupported, text_template="当前缺失3个成员。")
        iso_date = replace(unsupported, text_template="2026-09-01的数据不完整。")
        chinese_date = replace(unsupported, text_template="2026年9月1日的数据不完整。")
        with_fact = replace(unsupported, fact_ids=("fact_000001",))
        wrong_type = replace(unsupported, claim_type="attribution")

        valid = validate_claims(
            (
                unsupported,
                incomplete,
                numeric,
                ordinary_number,
                iso_date,
                chinese_date,
                with_fact,
                wrong_type,
            ),
            {},
            {},
        )

        self.assertEqual(2, len(valid))
        self.assertEqual(
            ["当前证据无法判断促销是否造成下降。", "当前数据不完整。"],
            [claim.text for claim in valid],
        )

    def test_unknown_claim_type_and_form_are_rejected(self):
        fact = _fact()
        evidence = {"ev_000001": _evidence()}
        facts = {fact.fact_id: fact}

        self.assertEqual(
            (),
            validate_claims((_claim(claim_type="forecast"),), evidence, facts),
        )
        self.assertEqual(
            (),
            validate_claims((_claim(claim_form="unknown"),), evidence, facts),
        )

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


if __name__ == "__main__":
    unittest.main()
