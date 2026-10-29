"""对 AI 声明执行确定性的证据、数字与因果措辞校验。"""

import re
from collections.abc import Mapping, Sequence

from app.entities.insight import Evidence, InsightClaim

_CLAIM_TYPES = {"trend", "attribution", "context", "limitation"}
_NUMBER_LITERAL = re.compile(
    r"\d{4}-\d{2}-\d{2}|\d{4}年\d{1,2}月\d{1,2}日"
    r"|[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
    r"(?:%|万元|亿元|万|亿|年|月|日)?"
)
_CAUSAL_WORDING = re.compile(
    r"导致|原因是|因此造成|造成|引起|使得|由于|是[^。！？]*的原因|的原因是"
)


def _number_literals(text: str) -> set[str]:
    return {match.group(0) for match in _NUMBER_LITERAL.finditer(text)}


def _causal_claim(text: str) -> bool:
    return _CAUSAL_WORDING.search(text) is not None


def validate_claims(
    claims: Sequence[InsightClaim],
    evidence: Mapping[str, Evidence],
) -> tuple[InsightClaim, ...]:
    valid = []
    for claim in claims:
        if claim.claim_type not in _CLAIM_TYPES:
            continue
        if claim.claim_type == "limitation" and not claim.evidence_refs:
            valid.append(claim)
            continue
        if not claim.evidence_refs or any(
            ref not in evidence for ref in claim.evidence_refs
        ):
            continue
        refs = [evidence[ref] for ref in claim.evidence_refs]
        if claim.claim_type in {"trend", "attribution"} and any(
            item.source != "metric" or not item.verified for item in refs
        ):
            continue
        allowed_literals = set().union(
            *(set(item.payload.get("number_literals", ())) for item in refs)
        )
        if not allowed_literals.issuperset(_number_literals(claim.text)):
            continue
        if claim.claim_type == "context" and _causal_claim(claim.text):
            continue
        valid.append(claim)
    return tuple(valid)
