import json
import unittest

import httpx
from langchain_core.runnables import RunnableLambda

from app.core.query_errors import QueryExecutionError
from app.core.resource_governance import RequestBudget
from app.entities.insight import AnalysisBlock, Evidence, InsightFact
from app.services.insight_narrative_service import InsightNarrativeService


class _Breaker:
    def __init__(self):
        self.before_calls = 0
        self.successes = 0
        self.failures = 0

    async def before_call(self):
        self.before_calls += 1

    async def record_success(self):
        self.successes += 1

    async def record_failure(self):
        self.failures += 1


def _service(response, calls, breaker, bindings=None):
    async def respond(prompt, **kwargs):
        calls.append(prompt)
        if isinstance(response, BaseException):
            raise response
        if isinstance(response, str):
            return response
        return json.dumps(response, ensure_ascii=False)

    model = RunnableLambda(respond)
    if bindings is not None:
        original_bind = model.bind

        def bind(**kwargs):
            bindings.append(kwargs)
            return original_bind(**kwargs)

        model.bind = bind
    return InsightNarrativeService(
        llm_client=model,
        circuit_breaker=breaker,
    )


def _fact(
    fact_id,
    evidence_id,
    *,
    value_kind="current",
    value="100",
    display_literals=("100",),
):
    return InsightFact(
        fact_id=fact_id,
        evidence_id=evidence_id,
        metric_member="ecommerce.gmv",
        value_kind=value_kind,
        value=value,
        display_literals=display_literals,
        period={"label": "2026-09"},
        filters=(),
        dimension_path=(),
        member=None,
    )


class InsightNarrativeServiceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.blocks = (
            AnalysisBlock(
                block_id="overview",
                block_type="metric_overview",
                title="指标概览",
                status="success",
                data={"raw_rows": [{"secret": "raw-row-secret"}]},
                evidence_refs=("metric-evidence",),
            ),
            AnalysisBlock(
                block_id="knowledge_graph",
                block_type="knowledge_graph_context",
                title="业务关系背景",
                status="success",
                data={"relation": "促销活动与GMV相关"},
                evidence_refs=("graph-evidence",),
            ),
        )
        self.evidence = {
            "metric-evidence": Evidence(
                evidence_id="metric-evidence",
                source="metric",
                verified=True,
                payload={
                    "number_literals": {"100", "20%", "9月"},
                    "raw_payload": "do-not-include",
                },
            ),
            "graph-evidence": Evidence(
                evidence_id="graph-evidence",
                source="knowledge_graph",
                verified=False,
                payload={
                    "number_literals": (),
                    "raw_payload": "graph-secret",
                },
            ),
        }
        self.facts = {
            "fact_000001": _fact("fact_000001", "metric-evidence"),
            "fact_000002": _fact(
                "fact_000002",
                "metric-evidence",
                value_kind="change_rate",
                value="-0.2",
                display_literals=("-20%",),
            ),
        }

    async def test_summarize_projects_allowed_facts_and_counts_rejections(self):
        calls = []
        breaker = _Breaker()
        service = _service(
            {
                "claims": [
                    {
                        "text": "模型直接文本999",
                        "claim_type": "trend",
                        "claim_form": "metric_value",
                        "fact_ids": ["fact_000001"],
                        "text_template": (
                            "{{fact_000001.period_label}}指标值{{fact_000001.display}}"
                        ),
                        "evidence_refs": ["metric-evidence"],
                    },
                    {
                        "claim_type": "attribution",
                        "claim_form": "member_decrease",
                        "fact_ids": ["fact_000002"],
                        "text_template": "{{fact_000002.display}}",
                        "evidence_refs": ["metric-evidence"],
                    },
                    {
                        "claim_type": "context",
                        "claim_form": "graph_relation",
                        "fact_ids": [],
                        "text_template": "促销活动导致GMV下降。",
                        "evidence_refs": ["graph-evidence"],
                    },
                    {
                        "claim_type": "context",
                        "claim_form": "graph_relation",
                        "fact_ids": [],
                        "text_template": "促销活动与GMV相关。",
                        "evidence_refs": ["graph-evidence"],
                    },
                    {
                        "claim_type": "limitation",
                        "claim_form": "unsupported_cause",
                        "fact_ids": [],
                        "text_template": "其他原因未被数据覆盖。",
                        "evidence_refs": [],
                    },
                ]
            },
            calls,
            breaker,
        )
        budget = RequestBudget.from_timeout(30, max_llm_calls=2)

        result = await service.summarize(
            blocks=self.blocks,
            evidence=self.evidence,
            facts=self.facts,
            instruction="归纳9月GMV变化",
            budget=budget,
        )

        self.assertEqual(
            ["trend", "context", "limitation"],
            [claim.claim_type for claim in result.claims],
        )
        self.assertEqual(2, result.rejected_count)
        self.assertEqual("2026-09指标值100", result.claims[0].text)
        self.assertNotIn("999", result.claims[0].text)
        self.assertEqual(1, budget.llm_calls)
        self.assertEqual(1, len(calls))
        prompt = calls[0]
        for required in (
            "你只负责选择事实和组织受控句式，不计算数字、不填写指标、周期或成员。",
            "text_template 只能使用",
            "图谱只能输出 graph_relation，不能证明因果。",
            "输出严格 JSON",
            "归纳9月GMV变化",
            "overview",
            "metric-evidence",
            "fact_000001",
            "2026-09",
            "-20%",
        ):
            self.assertIn(required, prompt)
        for forbidden in (
            "do-not-include",
            "graph-secret",
            "raw-row-secret",
            "number_literals",
        ):
            self.assertNotIn(forbidden, prompt)
        self.assertEqual(1, breaker.before_calls)
        self.assertEqual(1, breaker.successes)
        self.assertEqual(0, breaker.failures)

    async def test_summarize_binds_low_reasoning_and_json_output_for_model_call(self):
        calls = []
        bindings = []
        service = _service(
            {
                "claims": [
                    {
                        "claim_type": "trend",
                        "claim_form": "metric_value",
                        "fact_ids": ["fact_000001"],
                        "text_template": "{{fact_000001.display}}",
                        "evidence_refs": ["metric-evidence"],
                    }
                ]
            },
            calls,
            _Breaker(),
            bindings,
        )
        budget = RequestBudget.from_timeout(30, max_llm_calls=1)

        result = await service.summarize(
            blocks=self.blocks,
            evidence=self.evidence,
            facts=self.facts,
            instruction="归纳",
            budget=budget,
        )

        self.assertEqual(1, len(result.claims))
        self.assertEqual(
            [
                {
                    "reasoning_effort": "low",
                    "max_tokens": 4096,
                    "response_format": {"type": "json_object"},
                }
            ],
            bindings,
        )

    async def test_prompt_constrains_claim_forms_to_validator_contract(self):
        calls = []
        service = _service({"claims": []}, calls, _Breaker())
        budget = RequestBudget.from_timeout(30, max_llm_calls=1)

        with self.assertRaises(QueryExecutionError):
            await service.summarize(
                blocks=self.blocks,
                evidence=self.evidence,
                facts=self.facts,
                instruction="归纳",
                budget=budget,
            )

        prompt = calls[0]
        for required in (
            "claim_type 与 claim_form 只能按以下对应关系输出：",
            "trend → metric_value",
            "attribution → member_increase/member_decrease/member_flat/change_rate/structure_share/net_change_share",
            "context → graph_relation",
            "limitation → incomplete_data/unsupported_cause",
            "value_kind=current/baseline 只能输出 metric_value",
            "value_kind=change_rate/structure_share/net_change_share 必须输出同名 claim_form",
            "不得输出上述枚举之外的 claim_form",
        ):
            self.assertIn(required, prompt)
        self.assertNotIn("current_value", prompt)

    async def test_summarize_raises_when_all_claims_fail_validation(self):
        calls = []
        service = _service(
            {
                "claims": [
                    {
                        "claim_type": "attribution",
                        "claim_form": "member_decrease",
                        "fact_ids": ["fact_000002"],
                        "text_template": "{{fact_000002.display}}",
                        "evidence_refs": ["metric-evidence"],
                    }
                ]
            },
            calls,
            _Breaker(),
        )
        budget = RequestBudget.from_timeout(30, max_llm_calls=1)

        with self.assertRaises(QueryExecutionError) as raised:
            await service.summarize(
                blocks=self.blocks,
                evidence=self.evidence,
                facts=self.facts,
                instruction="归纳",
                budget=budget,
            )

        self.assertEqual("insight_llm_validation_failed", raised.exception.code)
        self.assertFalse(raised.exception.retryable)
        self.assertEqual(1, budget.llm_calls)

    async def test_summarize_excludes_facts_outside_allowed_blocks(self):
        calls = []
        service = _service(
            {
                "claims": [
                    {
                        "claim_type": "trend",
                        "claim_form": "metric_value",
                        "fact_ids": ["fact_000003"],
                        "text_template": "{{fact_000003.display}}",
                        "evidence_refs": ["unused-evidence"],
                    }
                ]
            },
            calls,
            _Breaker(),
        )
        evidence = {
            **self.evidence,
            "unused-evidence": Evidence(
                evidence_id="unused-evidence",
                source="metric",
                verified=True,
                payload={"raw_payload": "unused-secret"},
            ),
        }
        facts = {
            **self.facts,
            "fact_000003": _fact(
                "fact_000003",
                "unused-evidence",
                value="999",
                display_literals=("999",),
            ),
        }
        budget = RequestBudget.from_timeout(30, max_llm_calls=1)

        with self.assertRaises(QueryExecutionError) as raised:
            await service.summarize(
                blocks=self.blocks,
                evidence=evidence,
                facts=facts,
                instruction="归纳",
                budget=budget,
            )

        self.assertEqual("insight_llm_validation_failed", raised.exception.code)
        self.assertNotIn("unused-evidence", calls[0])
        self.assertNotIn("fact_000003", calls[0])
        self.assertNotIn("999", calls[0])
        self.assertNotIn("unused-secret", calls[0])

    async def test_summarize_enforces_budget_before_model_call(self):
        calls = []
        service = _service({"claims": []}, calls, _Breaker())
        budget = RequestBudget.from_timeout(30, max_llm_calls=1)
        budget.consume("llm")

        with self.assertRaises(QueryExecutionError) as raised:
            await service.summarize(
                blocks=self.blocks,
                evidence=self.evidence,
                facts=self.facts,
                instruction="归纳",
                budget=budget,
            )

        self.assertEqual("resource_budget_exceeded", raised.exception.code)
        self.assertEqual([], calls)

    async def test_malformed_json_is_a_validation_failure(self):
        calls = []
        service = _service("not-json", calls, _Breaker())
        budget = RequestBudget.from_timeout(30, max_llm_calls=1)

        with self.assertRaises(QueryExecutionError) as raised:
            await service.summarize(
                blocks=self.blocks,
                evidence=self.evidence,
                facts=self.facts,
                instruction="归纳",
                budget=budget,
            )

        self.assertEqual("insight_llm_validation_failed", raised.exception.code)

    async def test_malformed_claim_payload_is_a_validation_failure(self):
        calls = []
        service = _service(
            {
                "claims": [
                    {
                        "claim_type": "trend",
                        "claim_form": "metric_value",
                        "fact_ids": ["fact_000001"],
                        "text_template": 123,
                        "evidence_refs": ["metric-evidence"],
                    }
                ]
            },
            calls,
            _Breaker(),
        )
        budget = RequestBudget.from_timeout(30, max_llm_calls=1)

        with self.assertRaises(QueryExecutionError) as raised:
            await service.summarize(
                blocks=self.blocks,
                evidence=self.evidence,
                facts=self.facts,
                instruction="归纳",
                budget=budget,
            )

        self.assertEqual("insight_llm_validation_failed", raised.exception.code)

    async def test_timeout_preserves_resource_error_and_records_breaker_failure(self):
        calls = []
        breaker = _Breaker()
        service = _service(TimeoutError(), calls, breaker)
        budget = RequestBudget.from_timeout(30, max_llm_calls=1)

        with self.assertRaises(QueryExecutionError) as raised:
            await service.summarize(
                blocks=self.blocks,
                evidence=self.evidence,
                facts=self.facts,
                instruction="归纳",
                budget=budget,
            )

        self.assertEqual("resource_deadline_exceeded", raised.exception.code)
        self.assertEqual(1, breaker.failures)
        self.assertEqual(0, breaker.successes)

    async def test_transport_error_propagates_without_validation_mapping(self):
        calls = []
        breaker = _Breaker()
        service = _service(httpx.ConnectError("connect failed"), calls, breaker)
        budget = RequestBudget.from_timeout(30, max_llm_calls=1)

        with self.assertRaises(httpx.ConnectError):
            await service.summarize(
                blocks=self.blocks,
                evidence=self.evidence,
                facts=self.facts,
                instruction="归纳",
                budget=budget,
            )

        self.assertEqual(1, breaker.before_calls)


if __name__ == "__main__":
    unittest.main()
