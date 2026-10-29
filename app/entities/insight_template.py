"""洞察报告模板的领域定义。"""

from dataclasses import dataclass
from typing import Literal

from app.entities.insight import BlockDefinition
from app.entities.metric_query import TimeGranularity


@dataclass(frozen=True)
class InsightTemplateDefinition:
    template_id: str
    name: str
    metric_member: str
    version: int
    status: Literal["draft", "published", "builtin"]
    time_dimension: str
    trend_granularity: TimeGranularity
    blocks: tuple[BlockDefinition, ...]
    drill_dimensions: tuple[str, ...] = ()
    top_n: int = 5
    max_depth: int = 3
    empty_member_policy: Literal["zero", "missing"] = "missing"
