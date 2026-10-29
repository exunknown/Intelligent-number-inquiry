"""问数链路中的版本化知识图谱召回节点。"""

from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.state import DataAgentState
from app.core.log import logger
from app.services.insight_graph_evidence_service import (
    InsightGraphEvidenceService,
    _config_value,
    _stable_member_node_id,
)


def _empty_result(*, enabled: bool, degraded: bool = False, seed_count: int = 0):
    return {
        "retrieved_graph_nodes": [],
        "retrieved_graph_edges": [],
        "graph_paths": [],
        "graph_evidence_summary": {
            "enabled": enabled,
            "degraded": degraded,
            "seed_count": seed_count,
            "node_count": 0,
            "edge_count": 0,
            "path_count": 0,
        },
    }


def _seed_node_ids(state: DataAgentState) -> list[str]:
    seeds: list[str] = []

    def add(node_id: object) -> None:
        if isinstance(node_id, str) and node_id and node_id not in seeds:
            seeds.append(node_id)

    for column in state.get("retrieved_column_infos", []):
        add(f"column:{getattr(column, 'id', '')}")
    for value in state.get("retrieved_value_infos", []):
        column_id = getattr(value, "column_id", None)
        if isinstance(column_id, str):
            add(f"column:{column_id}")
        value_id = getattr(value, "id", None)
        if isinstance(value_id, str):
            add(f"value:{value_id}")
    for member in [
        *state.get("retrieved_cube_measures", []),
        *state.get("retrieved_cube_dimensions", []),
    ]:
        add(_stable_member_node_id(member))
        cube_name = getattr(member, "cube_name", None)
        if isinstance(cube_name, str):
            add(f"cube:{cube_name}")
        source_column_id = getattr(member, "source_column_id", None)
        if isinstance(source_column_id, str):
            add(f"column:{source_column_id}")
    return seeds


def _business_seed_node_ids(state: DataAgentState) -> list[str]:
    """从业务关键词生成稳定候选 ID，实际可见性仍由权限投影决定。"""

    terms: list[str] = []
    for value in [state.get("query", ""), *state.get("keywords", [])]:
        if not isinstance(value, str):
            continue
        normalized = value.strip()
        if normalized and normalized not in terms:
            terms.append(normalized)

    seeds: list[str] = []

    def add(node_id: str) -> None:
        if node_id not in seeds:
            seeds.append(node_id)

    for term in terms:
        segment = (
            term.replace("会员", "").replace("客户", "").replace("群体", "").strip()
        )
        if segment:
            add(f"segment:{segment}")
        for prefix in ("product", "category", "brand", "region"):
            add(f"{prefix}:{term}")
        if term in {"销售额", "成交金额", "成交额", "gmv"}:
            add("metric:sales_amount")
        if term in {"订单数", "订单量", "购买次数"}:
            add("metric:order_count")
    return seeds


async def recall_knowledge_graph(
    state: DataAgentState,
    runtime: Runtime[DataAgentContext],
    writer=None,
) -> dict[str, object]:
    """从当前发布版本召回有界图谱证据，故障时安全降级为空结果。"""

    writer = writer or runtime.stream_writer
    step = "知识图谱推理"
    writer({"type": "progress", "step": step, "status": "running"})
    query_intent = state.get("query_intent")
    if query_intent is not None and query_intent not in {"relation", "hybrid"}:
        result = _empty_result(enabled=False)
        result["graph_evidence_summary"] = {
            **result["graph_evidence_summary"],
            "skipped": True,
            "skip_reason": "query_intent_does_not_require_graph",
            "query_intent": query_intent,
        }
        writer(
            {
                "type": "progress",
                "step": step,
                "status": "success",
                "message": "按查询意图跳过业务知识图谱",
            }
        )
        return result
    context = runtime.context
    config = context.get("knowledge_graph_config", {})
    enabled = bool(_config_value(config, "enabled"))
    if not enabled:
        result = _empty_result(enabled=False)
        writer({"type": "progress", "step": step, "status": "success"})
        return result

    seed_ids = _seed_node_ids(state)
    for business_seed in _business_seed_node_ids(state):
        if business_seed not in seed_ids:
            seed_ids.append(business_seed)
    repository = context.get("knowledge_graph_repository")
    if "business_graph_snapshot_version" in context:
        release_version = context.get("business_graph_snapshot_version")
    else:
        # 兼容未经过 QueryService 组装的旧调试调用。
        release_version = context.get("metadata_release_version")
    if (
        repository is None
        or not isinstance(release_version, str)
        or not release_version
    ):
        result = _empty_result(enabled=True, degraded=True, seed_count=len(seed_ids))
        writer(
            {
                "type": "progress",
                "step": step,
                "status": "success",
                "message": "知识图谱不可用，已降级为空证据",
            }
        )
        return result
    if not seed_ids:
        result = _empty_result(enabled=True, seed_count=0)
        writer({"type": "progress", "step": step, "status": "success"})
        return result

    try:
        service = InsightGraphEvidenceService(repository, config)
        evidence = await service.recall_for_seed_ids(
            seed_node_ids=seed_ids,
            release_version=release_version,
            permissions=context["permissions"],
        )
        if evidence.payload["degraded"]:
            result = _empty_result(
                enabled=True,
                degraded=True,
                seed_count=len(seed_ids),
            )
            writer(
                {
                    "type": "progress",
                    "step": step,
                    "status": "success",
                    "message": "知识图谱召回失败，已降级为空证据",
                }
            )
            return result
        filtered_nodes = evidence.payload["nodes"]
        filtered_edges = evidence.payload["edges"]
        filtered_paths = evidence.payload["paths"]
        result = {
            "retrieved_graph_nodes": filtered_nodes,
            "retrieved_graph_edges": filtered_edges,
            "graph_paths": filtered_paths,
            "business_graph_snapshot_version": release_version,
            "graph_evidence_summary": {
                "enabled": True,
                "degraded": False,
                "seed_count": len(seed_ids),
                "node_count": len(filtered_nodes),
                "edge_count": len(filtered_edges),
                "path_count": len(filtered_paths),
            },
        }
        writer({"type": "progress", "step": step, "status": "success"})
        return result
    except Exception as error:
        logger.warning(
            "知识图谱召回降级 release_version={} seed_count={} error_type={} degraded=true",
            release_version,
            len(seed_ids),
            type(error).__name__,
        )
        result = _empty_result(enabled=True, degraded=True, seed_count=len(seed_ids))
        writer(
            {
                "type": "progress",
                "step": step,
                "status": "success",
                "message": "知识图谱召回失败，已降级为空证据",
            }
        )
        return result
