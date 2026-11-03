"""使用现有 LLM 选择受控事实，并在返回前执行服务端声明校验。"""

import json
from collections.abc import Mapping, Sequence

from langchain_core.exceptions import OutputParserException
from langchain_core.output_parsers import JsonOutputParser

from app.agent.llm import llm as default_llm
from app.core.query_errors import QueryExecutionError
from app.core.resource_governance import (
    RequestBudget,
    await_with_budget,
    get_dependency_breakers,
)
from app.entities.insight import (
    AnalysisBlock,
    Evidence,
    InsightClaim,
    InsightFact,
    NarrativeResult,
)
from app.prompt.prompt_loader import load_prompt
from app.services.insight_claim_validator import validate_claims

# 洞察归纳是短输出任务，仅本次调用降低推理预算并强制 JSON，避免影响共享 LLM 实例。
_NARRATIVE_MODEL_PARAMS = {
    "reasoning_effort": "low",
    "max_tokens": 4096,
    "response_format": {"type": "json_object"},
}


def _validation_error() -> QueryExecutionError:
    return QueryExecutionError(
        "insight_llm_validation_failed",
        "AI归纳未通过证据校验",
        False,
    )


def _parse_claims(output: object) -> tuple[InsightClaim, ...]:
    if not isinstance(output, dict) or not isinstance(output.get("claims"), list):
        raise _validation_error()
    claims = []
    for item in output["claims"]:
        if not isinstance(item, dict):
            raise _validation_error()
        claim_type = item.get("claim_type")
        claim_form = item.get("claim_form")
        fact_ids = item.get("fact_ids")
        text_template = item.get("text_template")
        evidence_refs = item.get("evidence_refs")
        if (
            not isinstance(claim_type, str)
            or not claim_type
            or not isinstance(claim_form, str)
            or not claim_form
            or not isinstance(fact_ids, list)
            or not all(isinstance(fact_id, str) and fact_id for fact_id in fact_ids)
            or not isinstance(text_template, str)
            or not text_template.strip()
            or not isinstance(evidence_refs, list)
            or not all(isinstance(ref, str) and ref for ref in evidence_refs)
        ):
            raise _validation_error()
        claims.append(
            InsightClaim(
                text="",
                claim_type=claim_type,
                evidence_refs=tuple(evidence_refs),
                claim_form=claim_form,
                fact_ids=tuple(fact_ids),
                text_template=text_template,
            )
        )
    return tuple(claims)


def _build_prompt(
    *,
    blocks: Sequence[AnalysisBlock],
    evidence: Mapping[str, Evidence],
    facts: Mapping[str, InsightFact],
    instruction: str,
) -> str:
    block_payload = [
        {
            "block_id": block.block_id,
            "block_type": block.block_type,
            "status": block.status,
            "evidence_refs": list(block.evidence_refs),
            "warnings": list(block.warnings),
        }
        for block in blocks
    ]
    evidence_payload = {
        evidence_id: {
            "source": item.source,
            "verified": item.verified,
            "complete": item.complete,
        }
        for evidence_id, item in sorted(evidence.items())
    }
    fact_payload = [
        {
            "fact_id": fact.fact_id,
            "evidence_id": fact.evidence_id,
            "value_kind": fact.value_kind,
            "display_literals": list(fact.display_literals),
            "period_label": fact.period.get("label"),
            "member": fact.member,
            "dimension_path": list(fact.dimension_path),
        }
        for fact in sorted(facts.values(), key=lambda item: item.fact_id)
    ]
    return "\n".join(
        [
            load_prompt("insight_summary").rstrip(),
            "Analysis block scopes JSON:",
            json.dumps(block_payload, ensure_ascii=False, indent=2),
            "Evidence states JSON:",
            json.dumps(evidence_payload, ensure_ascii=False, indent=2),
            "InsightFact JSON:",
            json.dumps(fact_payload, ensure_ascii=False, indent=2),
            "Instruction:",
            instruction,
        ]
    )


class InsightNarrativeService:
    def __init__(self, llm_client=None, circuit_breaker=None):
        self.llm_client = llm_client or default_llm
        self.circuit_breaker = circuit_breaker or get_dependency_breakers()["llm"]

    async def summarize(
        self,
        *,
        blocks: Sequence[AnalysisBlock],
        evidence: Mapping[str, Evidence],
        facts: Mapping[str, InsightFact],
        instruction: str,
        budget: RequestBudget,
    ) -> NarrativeResult:
        allowed_ids = {
            evidence_id for block in blocks for evidence_id in block.evidence_refs
        }
        allowed_evidence = {
            evidence_id: item
            for evidence_id, item in evidence.items()
            if evidence_id in allowed_ids
        }
        allowed_facts = {
            fact_id: item
            for fact_id, item in facts.items()
            if item.evidence_id in allowed_ids
        }
        prompt = _build_prompt(
            blocks=blocks,
            evidence=allowed_evidence,
            facts=allowed_facts,
            instruction=instruction,
        )
        chain = self.llm_client.bind(**_NARRATIVE_MODEL_PARAMS) | JsonOutputParser()
        budget.consume("llm")
        try:
            output = await await_with_budget(
                chain.ainvoke(prompt),
                budget,
                circuit_breaker=self.circuit_breaker,
                dependency="llm",
            )
        except OutputParserException as error:
            raise _validation_error() from error
        parsed = _parse_claims(output)
        valid = validate_claims(parsed, allowed_evidence, allowed_facts)
        if not valid:
            raise _validation_error()
        return NarrativeResult(
            claims=valid,
            rejected_count=len(parsed) - len(valid),
        )
