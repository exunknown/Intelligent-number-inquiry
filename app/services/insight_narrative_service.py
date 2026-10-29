"""使用现有 LLM 生成声明，并在返回前执行证据校验。"""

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
from app.entities.insight import AnalysisBlock, Evidence, InsightClaim
from app.prompt.prompt_loader import load_prompt
from app.services.insight_claim_validator import validate_claims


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
        text = item.get("text")
        claim_type = item.get("claim_type")
        evidence_refs = item.get("evidence_refs")
        if (
            not isinstance(text, str)
            or not text.strip()
            or not isinstance(claim_type, str)
            or not isinstance(evidence_refs, list)
            or not all(isinstance(ref, str) and ref for ref in evidence_refs)
        ):
            raise _validation_error()
        claims.append(
            InsightClaim(
                text=text,
                claim_type=claim_type,
                evidence_refs=tuple(evidence_refs),
            )
        )
    return tuple(claims)


def _build_prompt(
    *,
    blocks: Sequence[AnalysisBlock],
    evidence: Mapping[str, Evidence],
    instruction: str,
) -> str:
    block_payload = [block.to_event() for block in blocks]
    evidence_payload = {
        evidence_id: {
            "source": item.source,
            "verified": item.verified,
            "number_literals": sorted(
                str(value) for value in item.payload.get("number_literals", ())
            ),
        }
        for evidence_id, item in sorted(evidence.items())
    }
    return "\n".join(
        [
            load_prompt("insight_summary").rstrip(),
            "Analysis blocks JSON:",
            json.dumps(block_payload, ensure_ascii=False, indent=2, default=str),
            "Evidence JSON:",
            json.dumps(evidence_payload, ensure_ascii=False, indent=2),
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
        instruction: str,
        budget: RequestBudget,
    ) -> tuple[InsightClaim, ...]:
        allowed_ids = {
            evidence_id for block in blocks for evidence_id in block.evidence_refs
        }
        allowed_evidence = {
            evidence_id: item
            for evidence_id, item in evidence.items()
            if evidence_id in allowed_ids
        }
        prompt = _build_prompt(
            blocks=blocks,
            evidence=allowed_evidence,
            instruction=instruction,
        )
        chain = self.llm_client | JsonOutputParser()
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
        valid = validate_claims(_parse_claims(output), allowed_evidence)
        if not valid:
            raise _validation_error()
        return valid
