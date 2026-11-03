"""对 AI 声明执行确定性的事实槽位、证据与极性校验。"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from decimal import Decimal, InvalidOperation

from app.entities.insight import Evidence, InsightClaim, InsightFact

_CLAIM_TYPE_FORMS = {
    "trend": {"metric_value"},
    "attribution": {
        "member_increase",
        "member_decrease",
        "member_flat",
        "change_rate",
        "structure_share",
        "net_change_share",
    },
    "context": {"graph_relation"},
    "limitation": {"incomplete_data", "unsupported_cause"},
}
_MEMBER_POLARITY = {
    "member_decrease": lambda value: value < 0,
    "member_increase": lambda value: value > 0,
    "member_flat": lambda value: value == 0,
}
_EXACT_VALUE_KINDS = {"change_rate", "structure_share", "net_change_share"}
_COMPARISON_FORMS = {
    "metric_value",
    "member_increase",
    "member_decrease",
    "member_flat",
    "change_rate",
    "net_change_share",
}
_NON_DIRECTIONAL_FORMS = {"metric_value", "structure_share"}
_DIRECTION_WORDS = {
    "positive": ("增长", "拉动"),
    "negative": ("下降", "拖累"),
    "zero": ("持平",),
}
_NUMBER_LITERAL = re.compile(
    r"\d{4}-\d{2}-\d{2}|\d{4}年\d{1,2}月\d{1,2}日"
    r"|[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
    r"(?:%|万元|亿元|万|亿|年|月|日)?"
)
_CAUSAL_WORDING = re.compile(
    r"导致|原因是|因此造成|造成|引起|使得|由于|是[^。！？]*的原因|的原因是"
)
_PLACEHOLDER = re.compile(r"\{\{([^{}]+)\}\}")
_FACT_SLOT = re.compile(r"(fact_\d{6})\.(member|value|display|period_label)")
_CONTROLLED_WORDING = (
    "净变化贡献率",
    "结构占比",
    "变化率",
    "贡献率",
    "变化额",
    "指标值",
    "变化",
    "增长",
    "下降",
    "持平",
    "拉动",
    "拖累",
    "对比",
    "原值",
    "占比",
    "本期",
    "基期",
    "为",
    "在",
    "的",
    "和",
    "与",
    "及",
    "至",
    "较",
    "值",
)
_CONTROLLED_PUNCTUATION = re.compile(r"[\s，。！？；：、（）()\[\]【】,.!?;:]")


def _number_literals(text: str) -> set[str]:
    return {match.group(0) for match in _NUMBER_LITERAL.finditer(text)}


def _causal_claim(text: str) -> bool:
    return _CAUSAL_WORDING.search(text) is not None


def _contains_context_override(text: str, facts: Mapping[str, InsightFact]) -> bool:
    """指标、期间和成员必须走槽位，不能用同值事实改写业务上下文。"""

    for fact in facts.values():
        candidates = {
            fact.metric_member,
            fact.metric_member.rsplit(".", 1)[-1],
            fact.member,
            fact.period.get("label"),
        }
        candidates.update(
            str(item.get("value"))
            for item in fact.dimension_path
            if item.get("value") is not None
        )
        for candidate in candidates:
            if (
                isinstance(candidate, str)
                and candidate
                and candidate.casefold() in text.casefold()
            ):
                return True
    return False


def _has_only_controlled_wording(text: str) -> bool:
    remaining = text
    for wording in _CONTROLLED_WORDING:
        remaining = remaining.replace(wording, "")
    return not _CONTROLLED_PUNCTUATION.sub("", remaining)


def _render_template(
    claim: InsightClaim,
    facts: Mapping[str, InsightFact],
) -> str | None:
    template = claim.text_template
    if not isinstance(template, str) or not template.strip():
        return None
    placeholders = list(_PLACEHOLDER.finditer(template))
    for match in placeholders:
        parsed = _FACT_SLOT.fullmatch(match.group(1))
        if parsed is None or parsed.group(1) not in claim.fact_ids:
            return None
        if parsed.group(1) not in facts:
            return None
    residual = _PLACEHOLDER.sub("", template)
    if (
        "{" in residual
        or "}" in residual
        or any(character.isdigit() for character in residual)
        or (
            claim.claim_type in {"trend", "attribution"}
            and (
                not _has_only_controlled_wording(residual)
                or _contains_context_override(residual, facts)
            )
        )
    ):
        return None

    def render_slot(match):
        fact_id, slot = _FACT_SLOT.fullmatch(match.group(1)).groups()
        fact = facts[fact_id]
        if slot == "member":
            value = fact.member
        elif slot == "value":
            value = fact.value
        elif slot == "display":
            value = fact.display_literals[0] if fact.display_literals else None
        else:
            value = fact.period.get("label")
        if not isinstance(value, str) or not value:
            raise ValueError("empty fact slot")
        return value

    try:
        return _PLACEHOLDER.sub(render_slot, template)
    except (KeyError, ValueError):
        return None


def _canonical_context(value):
    if isinstance(value, dict):
        return tuple(
            (key, _canonical_context(item)) for key, item in sorted(value.items())
        )
    if isinstance(value, (list, tuple)):
        return tuple(_canonical_context(item) for item in value)
    return value


def _fact_context(fact):
    return (
        fact.metric_member,
        _canonical_context(fact.period),
        tuple(sorted(_canonical_context(item) for item in fact.filters)),
        _canonical_context(fact.dimension_path),
        fact.member,
    )


def _fact_business_context(fact):
    return (
        fact.metric_member,
        tuple(sorted(_canonical_context(item) for item in fact.filters)),
        _canonical_context(fact.dimension_path),
        fact.member,
    )


def _source_filters(scope):
    filters = []
    for item in (
        *scope.get("filters", ()),
        *scope.get("parent_filters", ()),
    ):
        normalized = _canonical_context(item)
        if normalized not in filters:
            filters.append(normalized)
    return tuple(sorted(filters))


def _raw_period_source(fact, evidence, expected_period):
    """读取并核验单期事实的唯一原始来源，拒绝被改写的映射。"""

    period = fact.period
    source_scopes = period.get("source_scopes")
    time_ranges = period.get("time_ranges")
    fingerprints = period.get("query_fingerprints")
    if any(
        not isinstance(mapping, dict) or len(mapping) != 1
        for mapping in (source_scopes, time_ranges, fingerprints)
    ):
        return None
    source_ids = set(source_scopes)
    if set(time_ranges) != source_ids or set(fingerprints) != source_ids:
        return None
    source_id = next(iter(source_ids))
    source = evidence.get(source_id)
    scope = source_scopes[source_id]
    time_range = time_ranges[source_id]
    fingerprint = fingerprints[source_id]
    if (
        source is None
        or source.source != "metric"
        or not source.verified
        or not source.complete
        or not isinstance(scope, dict)
        or not isinstance(time_range, dict)
        or not isinstance(fingerprint, str)
        or not fingerprint
    ):
        return None
    if _canonical_context(scope) != _canonical_context(
        source.payload.get("query_bindings") or {}
    ):
        return None
    if (
        scope.get("period") != expected_period
        or source.payload.get("query_fingerprint") != fingerprint
        or _canonical_context(time_range) != _canonical_context(scope.get("time_range"))
        or scope.get("metric_member") != fact.metric_member
        or _source_filters(scope)
        != tuple(sorted(_canonical_context(item) for item in fact.filters))
    ):
        return None
    for key in ("start", "end"):
        if key not in period or key not in time_range:
            return None
        if str(period[key]) != str(time_range[key]):
            return None
    return source_id, scope


def _raw_comparison_valid(bound_facts, evidence) -> bool:
    facts_by_period = {fact.period.get("kind"): fact for fact in bound_facts}
    if set(facts_by_period) != {"current", "baseline"}:
        return False
    current = facts_by_period["current"]
    baseline = facts_by_period["baseline"]
    if current.value_kind != "current" or baseline.value_kind != "baseline":
        return False
    if _fact_business_context(current) != _fact_business_context(baseline):
        return False
    current_source = _raw_period_source(current, evidence, "current")
    baseline_source = _raw_period_source(baseline, evidence, "comparison")
    if current_source is None or baseline_source is None:
        return False
    if current_source[0] == baseline_source[0]:
        return False

    def comparison_context(scope):
        return _canonical_context(
            {
                key: value
                for key, value in scope.items()
                if key not in {"period", "period_label", "time_range"}
            }
        )

    return comparison_context(current_source[1]) == comparison_context(
        baseline_source[1]
    )


def _fact_combination_valid(claim, bound_facts, evidence) -> bool:
    if len(bound_facts) == 1:
        return True
    if claim.claim_form not in _COMPARISON_FORMS:
        return False
    period_kinds = {fact.period.get("kind") for fact in bound_facts}
    if (
        claim.claim_form == "metric_value"
        and len(bound_facts) == 2
        and period_kinds == {"current", "baseline"}
    ):
        return _raw_comparison_valid(bound_facts, evidence)
    if bound_facts[0].period.get("kind") != "comparison":
        return False
    context = _fact_context(bound_facts[0])
    return all(_fact_context(fact) == context for fact in bound_facts[1:])


def _wording_polarity_valid(claim, bound_facts) -> bool:
    residual = _PLACEHOLDER.sub("", claim.text_template)
    directions = {
        direction
        for direction, words in _DIRECTION_WORDS.items()
        if any(word in residual for word in words)
    }
    if not directions:
        return True
    if claim.claim_form in _NON_DIRECTIONAL_FORMS or len(directions) != 1:
        return False
    direction = next(iter(directions))
    try:
        values = [Decimal(fact.value) for fact in bound_facts]
    except (InvalidOperation, ValueError):
        return False
    if direction == "positive":
        return all(value > 0 for value in values)
    if direction == "negative":
        return all(value < 0 for value in values)
    return all(value == 0 for value in values)


def _numeric_facts_valid(
    claim: InsightClaim,
    evidence: Mapping[str, Evidence],
    facts: Mapping[str, InsightFact],
) -> bool:
    if not claim.fact_ids or any(fact_id not in facts for fact_id in claim.fact_ids):
        return False
    bound_facts = [facts[fact_id] for fact_id in claim.fact_ids]
    if any(fact.value is None for fact in bound_facts):
        return False
    if not _fact_combination_valid(claim, bound_facts, evidence):
        return False
    if not _wording_polarity_valid(claim, bound_facts):
        return False
    if set(claim.evidence_refs) != {fact.evidence_id for fact in bound_facts}:
        return False
    for fact in bound_facts:
        item = evidence.get(fact.evidence_id)
        if (
            item is None
            or item.source != "metric"
            or not item.verified
            or not item.complete
        ):
            return False
    if claim.claim_form == "metric_value":
        return all(fact.value_kind in {"current", "baseline"} for fact in bound_facts)
    if claim.claim_form in _EXACT_VALUE_KINDS:
        return all(fact.value_kind == claim.claim_form for fact in bound_facts)
    if claim.claim_form in _MEMBER_POLARITY:
        try:
            return all(
                fact.value_kind == "change"
                and fact.value is not None
                and _MEMBER_POLARITY[claim.claim_form](Decimal(fact.value))
                for fact in bound_facts
            )
        except (InvalidOperation, ValueError):
            return False
    return False


def validate_claims(
    claims: Sequence[InsightClaim],
    evidence: Mapping[str, Evidence],
    facts: Mapping[str, InsightFact],
) -> tuple[InsightClaim, ...]:
    """返回已渲染声明；无效声明跳过，不抛出整批异常。"""

    valid = []
    for claim in claims:
        if (
            claim.claim_type not in _CLAIM_TYPE_FORMS
            or claim.claim_form not in _CLAIM_TYPE_FORMS[claim.claim_type]
        ):
            continue
        rendered = _render_template(claim, facts)
        if rendered is None:
            continue
        if claim.claim_type == "limitation":
            if claim.fact_ids or any(
                ref not in evidence for ref in claim.evidence_refs
            ):
                continue
        elif claim.claim_type == "context":
            if (
                claim.fact_ids
                or not claim.evidence_refs
                or any(
                    ref not in evidence or evidence[ref].source != "knowledge_graph"
                    for ref in claim.evidence_refs
                )
                or _causal_claim(rendered)
            ):
                continue
        elif not _numeric_facts_valid(claim, evidence, facts):
            continue
        valid.append(replace(claim, text=rendered))
    return tuple(valid)
