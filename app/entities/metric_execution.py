"""共享指标执行的输入输出，不携带 SSE 或 LangGraph 状态。"""

from dataclasses import dataclass

from app.core.resource_governance import RequestBudget
from app.entities.auth import QueryPrincipal


@dataclass(frozen=True)
class MetricExecutionRequest:
    cube_query: dict
    principal: QueryPrincipal
    metadata_release_version: str | None
    cacheable: bool = True
    budget: RequestBudget | None = None


@dataclass(frozen=True)
class MetricExecutionResult:
    data: list[dict]
    cube_query: dict
    verified: bool
