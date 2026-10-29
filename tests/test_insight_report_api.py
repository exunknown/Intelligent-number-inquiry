import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.entities.auth import AuthContext, PermissionSnapshot, QueryPrincipal
from app.entities.insight_report import InsightReportRequest
from main import app


def _principal() -> QueryPrincipal:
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
            allowed_tables=frozenset(),
            allowed_columns=frozenset(),
            allowed_department_ids=frozenset({"dept-1"}),
            sql_fallback_allowed=False,
        ),
    )


def _payload(*, save_report: bool = False) -> dict:
    return {
        "metric_member": "ecommerce.gmv",
        "template_id": None,
        "variables": {
            "current_period": {"start": "2026-09-01", "end": "2026-09-30"},
            "comparison_period": {"start": "2026-08-01", "end": "2026-08-31"},
            "filters": [],
            "drill_dimensions": [],
        },
        "save_report": save_report,
    }


class _Service:
    def __init__(self, events=(), delay_seconds: float = 0):
        self.events = events
        self.delay_seconds = delay_seconds
        self.calls = []

    async def generate(self, request, principal, request_id):
        self.calls.append((request, principal, request_id))
        for event in self.events:
            if self.delay_seconds:
                await asyncio.sleep(self.delay_seconds)
            yield event


class _AccessRepository:
    def __init__(self, trace=None):
        self.records = {}
        self.trace = trace if trace is not None else []

    async def save(self, request_id, access):
        self.trace.append("access")
        self.records[request_id] = access

    async def get(self, request_id):
        return self.records.get(request_id)


class _EventRepository:
    def __init__(self, trace=None):
        self.frames = []
        self.trace = trace if trace is not None else []

    async def append_frame(self, request_id, sequence, frame):
        self.trace.append("frame")
        self.frames.append((request_id, sequence, frame))


class InsightReportSchemaTest(unittest.TestCase):
    def test_request_schema_converts_to_domain_request(self):
        from app.api.schemas.insight_report_schema import InsightReportGenerateSchema

        request = InsightReportGenerateSchema.model_validate(_payload()).to_domain()

        self.assertIsInstance(request, InsightReportRequest)
        self.assertEqual("2026-09-01", request.variables.current_period.start)
        self.assertEqual("2026-08-31", request.variables.comparison_period.end)
        self.assertFalse(request.save_report)

    def test_request_schema_rejects_invalid_dates(self):
        from app.api.schemas.insight_report_schema import InsightReportGenerateSchema

        payload = _payload()
        payload["variables"]["current_period"] = {
            "start": "2026-09-31",
            "end": "2026-09-30",
        }
        with self.assertRaises(ValidationError):
            InsightReportGenerateSchema.model_validate(payload)

        payload = _payload()
        payload["variables"]["current_period"] = {
            "start": "2026-10-01",
            "end": "2026-09-30",
        }
        with self.assertRaises(ValidationError):
            InsightReportGenerateSchema.model_validate(payload)


class InsightReportApiTest(unittest.IsolatedAsyncioTestCase):
    def test_generate_and_replay_routes_are_registered(self):
        paths = {route.path for route in app.routes}

        self.assertIn("/api/insight-reports/generate", paths)
        self.assertIn("/api/insight-reports/events/{request_id}", paths)

    def test_disabled_report_short_circuits_other_dependencies(self):
        from app.api.dependencies import (
            get_insight_report_access_repository,
            get_insight_report_service,
            get_sse_event_repository,
        )
        from app.security.dependencies import get_insight_report_principal

        async def fail_if_called():
            raise AssertionError("disabled report executed another dependency")

        overrides = {
            get_insight_report_service: fail_if_called,
            get_insight_report_access_repository: fail_if_called,
            get_sse_event_repository: fail_if_called,
            get_insight_report_principal: fail_if_called,
        }
        app.dependency_overrides.update(overrides)
        try:
            response = TestClient(app).post(
                "/api/insight-reports/generate",
                json=_payload(),
            )
        finally:
            for dependency in overrides:
                app.dependency_overrides.pop(dependency, None)

        self.assertEqual(404, response.status_code)

    async def test_generate_streams_single_terminal_and_saves_access_first(self):
        from app.api.routers.insight_report_router import (
            generate_insight_report_handler,
        )
        from app.api.schemas.insight_report_schema import InsightReportGenerateSchema

        service = _Service(
            [
                {"type": "report_result", "status": "completed", "warnings": []},
                {"type": "error", "code": "internal_error"},
            ]
        )
        trace = []
        access_repository = _AccessRepository(trace)
        event_repository = _EventRepository(trace)
        response = await generate_insight_report_handler(
            report=InsightReportGenerateSchema.model_validate(_payload()),
            insight_report_service=service,
            principal=_principal(),
            event_repository=event_repository,
            access_repository=access_repository,
        )
        frames = [frame async for frame in response.body_iterator]

        payloads = [
            json.loads(
                next(line for line in frame.splitlines() if line.startswith("data: "))[
                    6:
                ]
            )
            for frame in frames
        ]
        self.assertEqual(1, sum(item["type"] == "report_result" for item in payloads))
        self.assertFalse(any(item["type"] == "error" for item in payloads))
        self.assertEqual("access", event_repository.trace[0])
        self.assertEqual("access", access_repository.trace[0])
        self.assertEqual("user-1", access_repository.records["1"].user_id)
        self.assertEqual("text/event-stream", response.media_type)

    async def test_generate_emits_heartbeat_while_service_is_pending(self):
        from app.api.routers.insight_report_router import (
            generate_insight_report_handler,
        )
        from app.api.schemas.insight_report_schema import InsightReportGenerateSchema
        from app.conf.app_config import app_config

        service = _Service(
            [{"type": "report_result", "status": "completed", "warnings": []}],
            delay_seconds=0.01,
        )
        with patch.object(app_config.sse, "heartbeat_seconds", 0.001):
            response = await generate_insight_report_handler(
                report=InsightReportGenerateSchema.model_validate(_payload()),
                insight_report_service=service,
                principal=_principal(),
                event_repository=_EventRepository(),
                access_repository=_AccessRepository(),
            )
            frames = [frame async for frame in response.body_iterator]

        self.assertTrue(any('"type": "heartbeat"' in frame for frame in frames))
        self.assertTrue(any('"type": "report_result"' in frame for frame in frames))

    async def test_save_without_writer_returns_stable_error_before_dependencies(self):
        from app.api.routers.insight_report_router import (
            generate_insight_report_handler,
        )
        from app.api.schemas.insight_report_schema import InsightReportGenerateSchema
        from app.services.insight_report_service import InsightReportService

        service = InsightReportService(
            semantic_model_repository=None,
            template_provider=None,
            metric_execution=None,
        )
        response = await generate_insight_report_handler(
            report=InsightReportGenerateSchema.model_validate(
                _payload(save_report=True)
            ),
            insight_report_service=service,
            principal=_principal(),
            event_repository=_EventRepository(),
            access_repository=_AccessRepository(),
        )
        frames = [frame async for frame in response.body_iterator]

        self.assertEqual(1, len(frames))
        self.assertIn('"code": "insight_report_store_unavailable"', frames[0])

    def test_query_schema_and_body_limit_remain_compatible(self):
        from fastapi import FastAPI

        from app.api.schemas.query_schema import QuerySchema
        from app.core.resource_governance import QueryBodyLimitMiddleware

        self.assertEqual(
            {"query", "session_id", "include_attached_metrics"},
            set(QuerySchema.model_fields),
        )
        limited_app = FastAPI()
        limited_app.add_middleware(QueryBodyLimitMiddleware, max_bytes=8)
        for path in ("/api/query", "/api/insight-reports/generate"):
            limited_app.add_api_route(path, lambda: None, methods=["POST"])
        client = TestClient(limited_app)

        for path in ("/api/query", "/api/insight-reports/generate"):
            response = client.post(path, content=b"123456789")
            self.assertEqual(413, response.status_code, path)

    async def test_graph_initialization_failure_degrades_report_dependency(self):
        from app.api.dependencies import get_insight_knowledge_graph_repository

        with patch(
            "app.api.dependencies.get_knowledge_graph_repository",
            new=AsyncMock(side_effect=RuntimeError("neo4j unavailable")),
        ):
            repository = await get_insight_knowledge_graph_repository(SimpleNamespace())

        self.assertIsNone(repository)


if __name__ == "__main__":
    unittest.main()
