"""洞察执行计划、证据和对外分析块的领域对象。"""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from app.entities.metric_query import AbsoluteTimeRange, MetricFilter, TimeGranularity

BlockType = Literal[
    "metric_overview",
    "trend",
    "structure_contribution",
    "change_contribution",
    "drilldown",
    "knowledge_graph_context",
    "ai_summary",
    "static_text",
]
BlockStatus = Literal["success", "partial", "error"]


def _json_value(value):
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    return value


@dataclass(frozen=True)
class Evidence:
    evidence_id: str
    source: Literal["metric", "knowledge_graph"]
    verified: bool
    payload: dict
    parent_evidence_id: str | None = None
    metadata_release_version: str | None = None
    graph_snapshot_version: str | None = None


@dataclass(frozen=True)
class AnalysisBlock:
    block_id: str
    block_type: BlockType
    title: str
    status: BlockStatus
    data: dict
    evidence_refs: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    def to_event(self) -> dict:
        return {
            "type": "analysis_block",
            "block_id": self.block_id,
            "block_type": self.block_type,
            "title": self.title,
            "status": self.status,
            "data": _json_value(self.data),
            "evidence_refs": list(self.evidence_refs),
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class InsightClaim:
    text: str
    claim_type: Literal["trend", "attribution", "context", "limitation"]
    evidence_refs: tuple[str, ...]


@dataclass(frozen=True)
class ReportVariables:
    current_period: AbsoluteTimeRange
    comparison_period: AbsoluteTimeRange
    filters: tuple[MetricFilter, ...] = ()
    drill_dimensions: tuple[str, ...] = ()


@dataclass(frozen=True)
class BlockDefinition:
    block_id: str
    block_type: BlockType
    title: str
    depends_on: tuple[str, ...] = ()
    config: dict = field(default_factory=dict)


@dataclass(frozen=True)
class AnalysisPlan:
    metric_member: str
    time_dimension: str
    variables: ReportVariables
    trend_granularity: TimeGranularity
    blocks: tuple[BlockDefinition, ...]
    top_n: int = 5
    max_depth: int = 3
    max_queries: int = 32
    max_members: int = 500
    empty_member_policy: Literal["zero", "missing"] = "missing"
    template_id: str | None = None
    template_version: int | None = None
    template_version_id: str | None = None


@dataclass(slots=True)
class InsightQueryBudget:
    max_queries: int
    max_members: int
    queries: int = 0
    members: int = 0

    def consume_query(self) -> None:
        if self.queries + 1 > self.max_queries:
            raise ValueError("query budget exhausted")
        self.queries += 1

    def consume_members(self, member_count: int) -> None:
        if member_count < 0:
            raise ValueError("member_count must not be negative")
        if self.members + member_count > self.max_members:
            raise ValueError("member budget exhausted")
        self.members += member_count
