"""Execute a validated Cube metric query."""

from dataclasses import asdict, is_dataclass
from typing import Any

from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.state import DataAgentState, build_turn_context_payload
from app.core.log import logger
from app.entities.auth import QueryPrincipal
from app.entities.metric_execution import MetricExecutionRequest


async def execute_cube_query(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """Execute a validated Cube query and emit a verified result."""

    writer = runtime.stream_writer
    step = "执行指标查询"
    writer({"type": "progress", "step": step, "status": "running"})
    writer(
        {
            "type": "audit",
            "cube_query": state["cube_query"],
            "query_mode": "metric",
        }
    )

    try:
        auth = runtime.context["auth"]
        permissions = runtime.context["permissions"]
        cube_query = state["cube_query"]
        metric_result_cacheable = state.get("metric_result_cacheable")
        if metric_result_cacheable is None:
            metric_result_cacheable = not _contains_high_volatility_value(
                state.get("metric_query_decision") or cube_query
            )
        execution = await runtime.context["metric_execution_service"].execute(
            MetricExecutionRequest(
                cube_query=cube_query,
                principal=QueryPrincipal(auth=auth, permissions=permissions),
                metadata_release_version=runtime.context.get(
                    "metadata_release_version"
                ),
                cacheable=metric_result_cacheable,
                budget=runtime.context.get("resource_budget"),
            )
        )
        result = execution.data
        logger.info("Cube query completed rows={}", len(result))
        writer(
            {
                "type": "audit",
                "turn_context": build_turn_context_payload(
                    {**state, "query_mode": "metric"},
                    {"row_count": len(result), "verified": True},
                ),
            }
        )
        writer({"type": "progress", "step": step, "status": "success"})
        writer(
            {
                "type": "result",
                "data": result,
                "source": "metric",
                "verified": execution.verified,
                "warning": None,
            }
        )
    except Exception as e:
        logger.error("{} failed error_type={}", step, type(e).__name__)
        writer({"type": "progress", "step": step, "status": "error"})
        raise


def _contains_high_volatility_value(value: Any) -> bool:
    """识别不适合缓存或需要极短 TTL 的实时语义。"""

    if is_dataclass(value):
        return _contains_high_volatility_value(asdict(value))
    if isinstance(value, str):
        normalized = value.strip().lower()
        return any(term in normalized for term in ("today", "latest", "real-time"))
    if isinstance(value, dict):
        return any(_contains_high_volatility_value(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_high_volatility_value(item) for item in value)
    return False
