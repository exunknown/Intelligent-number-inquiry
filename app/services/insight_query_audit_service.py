"""洞察派生指标查询的独立审计适配器。"""

import asyncio
from dataclasses import asdict
from uuid import UUID

from app.core.context import request_id_ctx_var
from app.core.log import logger
from app.entities.query_audit import QueryAuditRecord


def _json_safe(value):
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, UUID):
        return str(value)
    return value


class InsightQueryAuditService:
    def __init__(self, repository=None):
        self.repository = repository
        # 并发派生查询共用请求级 AsyncSession，审计写入必须串行
        self._save_lock = asyncio.Lock()

    async def record(
        self,
        *,
        root_request_id: str,
        sequence: int,
        principal,
        decision,
        execution,
        insight_context: dict,
        outcome: str,
        duration_ms: int,
        error_code: str | None = None,
        metadata_release_version: str | None = None,
        business_graph_snapshot_version: str | None = None,
    ) -> None:
        if self.repository is None:
            return
        metric_query = (
            _json_safe(asdict(decision.query)) if decision.query is not None else {}
        )
        metric_query["insight_context"] = _json_safe(insight_context)
        record = QueryAuditRecord(
            user_id=principal.auth.user_id,
            username=principal.auth.username,
            roles=tuple(sorted(principal.auth.roles)),
            policy_version=principal.permissions.policy_version,
            allowed_department_ids=tuple(
                sorted(principal.permissions.allowed_department_ids)
            ),
            authz_outcome=(
                "allowed" if principal.permissions.allowed_department_ids else "denied"
            ),
            query_text="",
            query_mode="insight",
            route_reason="insight_derived_query",
            metric_query=metric_query,
            cube_query=_json_safe(execution.cube_query),
            sql=None,
            outcome=outcome,
            error_code=error_code,
            verified=execution.verified,
            duration_ms=max(0, int(duration_ms)),
            result_row_count=len(execution.data),
            metadata_release_version=metadata_release_version,
            business_graph_snapshot_version=business_graph_snapshot_version,
        )
        token = request_id_ctx_var.set(f"{root_request_id}:{sequence}")
        try:
            async with self._save_lock:
                await self.repository.save(record)
        except Exception:
            logger.warning(
                "Failed to save insight query audit root_request_id={} sequence={}",
                root_request_id,
                sequence,
            )
        finally:
            request_id_ctx_var.reset(token)
