"""报告内受控事实身份、期间来源读取与服务端展示字面量。"""

from dataclasses import dataclass
from decimal import Decimal

from app.entities.insight import Evidence, InsightFact


@dataclass(frozen=True)
class EvidencePeriodSource:
    evidence_id: str
    bindings: dict
    query_fingerprint: str | None


def source_period_metadata(sources) -> dict:
    """以来源证据 ID 保留事实所需的查询映射与绝对时间范围。"""

    sources = tuple(sources)
    return {
        "source_scopes": {source.evidence_id: source.bindings for source in sources},
        "time_ranges": {
            source.evidence_id: source.bindings["time_range"]
            for source in sources
            if "time_range" in source.bindings
        },
        "query_fingerprints": {
            source.evidence_id: source.query_fingerprint for source in sources
        },
    }


def evidence_period_sources(
    evidence: Evidence,
    period: str,
) -> tuple[EvidencePeriodSource, ...]:
    """经期间索引读取全部来源，不用期间覆盖或首项代替来源身份。"""

    source_period = "comparison" if period == "baseline" else period
    bindings = evidence.payload.get("query_bindings") or {}
    period_index = bindings.get("period_index")
    if period_index is None:
        if bindings.get("period") != source_period:
            return ()
        return (
            EvidencePeriodSource(
                evidence_id=evidence.evidence_id,
                bindings=bindings,
                query_fingerprint=evidence.payload.get("query_fingerprint"),
            ),
        )
    source_scopes = bindings.get("source_scopes") or {}
    fingerprints = evidence.payload.get("query_fingerprints") or {}
    return tuple(
        EvidencePeriodSource(
            evidence_id=source_id,
            bindings=source_scopes[source_id],
            query_fingerprint=fingerprints[source_id],
        )
        for source_id in period_index.get(source_period, ())
    )


def percentage_display(value: Decimal) -> str:
    text = format(value * 100, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return f"{text}%"


class FactRegistry(dict[str, InsightFact]):
    def __init__(self):
        super().__init__()
        self._sequence = 0

    def register(self, **values) -> InsightFact:
        self._sequence += 1
        fact = InsightFact(fact_id=f"fact_{self._sequence:06d}", **values)
        if fact.fact_id in self:
            raise ValueError("duplicate fact id")
        self[fact.fact_id] = fact
        return fact
