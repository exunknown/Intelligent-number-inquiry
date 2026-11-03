import asyncio
import json
import unittest
import uuid

from sqlalchemy.exc import InvalidRequestError

from app.core.context import request_id_ctx_var
from app.entities.auth import AuthContext, PermissionSnapshot, QueryPrincipal
from app.entities.metric_execution import MetricExecutionResult
from app.entities.metric_query import MetricQuery, MetricQueryDecision
from app.repositories.mysql.meta.query_audit_repository import QueryAuditRepository
from app.services.insight_query_audit_service import InsightQueryAuditService


class _Repository:
    def __init__(self, error=None):
        self.error = error
        self.record = None
        self.request_id = None

    async def save(self, record):
        self.record = record
        self.request_id = request_id_ctx_var.get()
        if self.error is not None:
            raise self.error


class _ConcurrentGuardSession:
    """模拟请求级 AsyncSession 的并发护栏：提交进行中禁止并发操作。"""

    def __init__(self):
        self.saved = []
        self._pending = None
        self._provisioning = False

    def add(self, model):
        if self._provisioning:
            raise InvalidRequestError(
                "This session is provisioning a new connection; "
                "concurrent operations are not permitted"
            )
        self._pending = model

    async def commit(self):
        if self._provisioning:
            raise InvalidRequestError(
                "This session is provisioning a new connection; "
                "concurrent operations are not permitted"
            )
        self._provisioning = True
        try:
            await asyncio.sleep(0)
            self.saved.append(self._pending)
            self._pending = None
        finally:
            self._provisioning = False

    async def rollback(self):
        self._pending = None
        self._provisioning = False


def _principal():
    return QueryPrincipal(
        auth=AuthContext(
            user_id="user-1",
            username="analyst",
            roles=frozenset({"analyst"}),
            token_id="token-1",
            issued_at=1,
            expires_at=2,
        ),
        permissions=PermissionSnapshot(
            policy_version=7,
            allowed_metrics=frozenset({"ecommerce.gmv"}),
            allowed_tables=frozenset({"fact_order"}),
            allowed_columns=frozenset({"fact_order.amount"}),
            allowed_department_ids=frozenset({"D001"}),
            sql_fallback_allowed=False,
        ),
    )


def _decision():
    cube_query = {"measures": ["ecommerce.gmv"], "limit": 500}
    return MetricQueryDecision(
        status="matched",
        reason=None,
        query=MetricQuery(
            measures=("ecommerce.gmv",),
            dimensions=(),
            filters=(),
            time=None,
            order_by=(),
            limit=500,
        ),
        cube_query=cube_query,
    )


class InsightQueryAuditServiceTest(unittest.IsolatedAsyncioTestCase):
    async def test_record_uses_root_sequence_and_insight_context(self):
        repository = _Repository()
        service = InsightQueryAuditService(repository)
        decision = _decision()
        execution = MetricExecutionResult(
            data=[{"ecommerce.gmv": "100"}],
            cube_query=decision.cube_query,
            verified=True,
        )
        context = {
            "root_request_id": "root-1",
            "parent_request_id": "root-1:0",
            "block_id": "overview",
            "depth": 0,
            "dimension_path": [],
        }
        token = request_id_ctx_var.set("http-request-1")
        try:
            await service.record(
                root_request_id="root-1",
                sequence=2,
                principal=_principal(),
                decision=decision,
                execution=execution,
                insight_context=context,
                outcome="success",
                duration_ms=12,
                metadata_release_version="release-1",
            )
            self.assertEqual("http-request-1", request_id_ctx_var.get())
        finally:
            request_id_ctx_var.reset(token)

        self.assertEqual("root-1:2", repository.request_id)
        record = repository.record
        self.assertEqual("insight", record.query_mode)
        self.assertEqual("insight_derived_query", record.route_reason)
        self.assertEqual(["ecommerce.gmv"], record.metric_query["measures"])
        self.assertEqual(context, record.metric_query["insight_context"])
        self.assertEqual(decision.cube_query, record.cube_query)
        self.assertEqual("success", record.outcome)
        self.assertTrue(record.verified)
        self.assertEqual(1, record.result_row_count)
        self.assertEqual("release-1", record.metadata_release_version)
        self.assertNotIn("token", record.metric_query)
        self.assertNotIn("prompt", record.metric_query)

    async def test_audit_failure_is_swallowed_and_context_is_restored(self):
        repository = _Repository(error=RuntimeError("database unavailable"))
        service = InsightQueryAuditService(repository)
        decision = _decision()
        execution = MetricExecutionResult(
            data=[],
            cube_query=decision.cube_query,
            verified=False,
        )
        token = request_id_ctx_var.set("http-request-2")
        try:
            await service.record(
                root_request_id="root-2",
                sequence=1,
                principal=_principal(),
                decision=decision,
                execution=execution,
                insight_context={},
                outcome="error",
                error_code="cube_timeout",
                duration_ms=5,
            )
            self.assertEqual("http-request-2", request_id_ctx_var.get())
        finally:
            request_id_ctx_var.reset(token)

    async def test_uuid_root_request_id_is_stored_as_string_in_audit_json(self):
        repository = _Repository()
        service = InsightQueryAuditService(repository)
        decision = _decision()
        execution = MetricExecutionResult(
            data=[{"ecommerce.gmv": "100"}],
            cube_query=decision.cube_query,
            verified=True,
        )
        root_request_id = uuid.uuid4()

        await service.record(
            root_request_id=root_request_id,
            sequence=2,
            principal=_principal(),
            decision=decision,
            execution=execution,
            insight_context={
                "root_request_id": root_request_id,
                "parent_request_id": root_request_id,
                "block_id": "overview",
                "depth": 0,
                "dimension_path": [],
            },
            outcome="success",
            duration_ms=1,
        )

        insight_context = repository.record.metric_query["insight_context"]
        self.assertEqual(str(root_request_id), insight_context["root_request_id"])
        self.assertEqual(str(root_request_id), insight_context["parent_request_id"])
        json.dumps(repository.record.metric_query)
        json.dumps(repository.record.cube_query)
        self.assertEqual(f"{root_request_id}:2", repository.request_id)


class InsightQueryAuditServiceConcurrencyTest(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_records_share_session_without_write_loss(self):
        session = _ConcurrentGuardSession()
        service = InsightQueryAuditService(QueryAuditRepository(session))
        decision = _decision()
        execution = MetricExecutionResult(
            data=[{"ecommerce.gmv": "100"}],
            cube_query=decision.cube_query,
            verified=True,
        )

        async def record(sequence):
            await service.record(
                root_request_id="root-1",
                sequence=sequence,
                principal=_principal(),
                decision=decision,
                execution=execution,
                insight_context={
                    "root_request_id": "root-1",
                    "parent_request_id": "root-1",
                    "block_id": "overview",
                    "depth": 0,
                    "dimension_path": [],
                },
                outcome="success",
                duration_ms=1,
            )

        await asyncio.gather(record(1), record(2))

        self.assertEqual(2, len(session.saved))
        self.assertEqual(
            ["root-1:1", "root-1:2"],
            sorted(model.request_id for model in session.saved),
        )


if __name__ == "__main__":
    unittest.main()
