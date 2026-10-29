import json
import unittest

import httpx
from langchain_core.runnables import RunnableLambda

from app.core.query_errors import QueryExecutionError
from app.core.resource_governance import RequestBudget
from app.entities.insight import AnalysisBlock, Evidence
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


def _service(response, calls, breaker):
    async def respond(prompt):
        calls.append(prompt)
        if isinstance(response, BaseException):
            raise response
        if isinstance(response, str):
            return response
        return json.dumps(response, ensure_ascii=False)

    return InsightNarrativeService(
        llm_client=RunnableLambda(respond),
        circuit_breaker=breaker,
    )


class InsightNarrativeServiceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.blocks = (
            AnalysisBlock(
                block_id="overview",
                block_type="metric_overview",
                title="指标概览",
                status="success",
                data={"current": "100", "period": "9月"},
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

    async def test_summarize_projects_allowed_inputs_and_filters_claims(self):
        calls = []
        breaker = _Breaker()
        service = _service(
            {
                "claims": [
                    {
                        "text": "9月GMV为100，下降20%。",
                        "claim_type": "trend",
                        "evidence_refs": ["metric-evidence"],
                    },
                    {
                        "text": "GMV下降30%。",
                        "claim_type": "attribution",
                        "evidence_refs": ["metric-evidence"],
                    },
                    {
                        "text": "促销活动导致GMV下降。",
                        "claim_type": "context",
                        "evidence_refs": ["graph-evidence"],
                    },
                    {
                        "text": "其他原因未被数据覆盖。",
                        "claim_type": "limitation",
                        "evidence_refs": [],
                    },
                ]
            },
            calls,
            breaker,
        )
        budget = RequestBudget.from_timeout(30, max_llm_calls=2)

        claims = await service.summarize(
            blocks=self.blocks,
            evidence=self.evidence,
            instruction="归纳9月GMV变化",
            budget=budget,
        )

        self.assertEqual(
            ["trend", "limitation"], [claim.claim_type for claim in claims]
        )
        self.assertEqual(1, budget.llm_calls)
        self.assertEqual(1, len(calls))
        prompt = calls[0]
        for required in (
            "你只负责归纳，不计算新数字。",
            "每条 trend/attribution 声明必须引用指标证据。",
            "图谱只能表达关联，不能证明因果。",
            "数据未覆盖时输出 limitation，不得补充外部常识作为事实。",
            "输出严格 JSON",
            "归纳9月GMV变化",
            "overview",
            "metric-evidence",
            "20%",
        ):
            self.assertIn(required, prompt)
        self.assertNotIn("do-not-include", prompt)
        self.assertNotIn("graph-secret", prompt)
        self.assertEqual(1, breaker.before_calls)
        self.assertEqual(1, breaker.successes)
        self.assertEqual(0, breaker.failures)

    async def test_summarize_raises_when_all_claims_fail_validation(self):
        calls = []
        service = _service(
            {
                "claims": [
                    {
                        "text": "GMV下降30%。",
                        "claim_type": "attribution",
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
                instruction="归纳",
                budget=budget,
            )

        self.assertEqual("insight_llm_validation_failed", raised.exception.code)
        self.assertFalse(raised.exception.retryable)
        self.assertEqual(1, budget.llm_calls)

    async def test_summarize_excludes_evidence_outside_allowed_blocks(self):
        calls = []
        service = _service(
            {
                "claims": [
                    {
                        "text": "GMV为999。",
                        "claim_type": "trend",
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
                payload={"number_literals": {"999"}},
            ),
        }
        budget = RequestBudget.from_timeout(30, max_llm_calls=1)

        with self.assertRaises(QueryExecutionError) as raised:
            await service.summarize(
                blocks=self.blocks,
                evidence=evidence,
                instruction="归纳",
                budget=budget,
            )

        self.assertEqual("insight_llm_validation_failed", raised.exception.code)
        self.assertNotIn("unused-evidence", calls[0])
        self.assertNotIn("999", calls[0])

    async def test_summarize_enforces_budget_before_model_call(self):
        calls = []
        service = _service({"claims": []}, calls, _Breaker())
        budget = RequestBudget.from_timeout(30, max_llm_calls=1)
        budget.consume("llm")

        with self.assertRaises(QueryExecutionError) as raised:
            await service.summarize(
                blocks=self.blocks,
                evidence=self.evidence,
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
                        "text": 123,
                        "claim_type": "trend",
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
                instruction="归纳",
                budget=budget,
            )

        self.assertEqual(1, breaker.before_calls)


if __name__ == "__main__":
    unittest.main()
