import inspect
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import get_args

from fastapi import HTTPException

from app.entities.auth import AuthContext, PermissionSnapshot, QueryPrincipal


def _auth(user_id: str = "user-1") -> AuthContext:
    return AuthContext(
        user_id=user_id,
        username="analyst",
        roles=frozenset({"analyst"}),
        token_id="token-1",
        issued_at=1,
        expires_at=2,
    )


def _permissions(
    *, policy_version: int = 7, departments=frozenset({"dept-1"})
) -> PermissionSnapshot:
    return PermissionSnapshot(
        policy_version=policy_version,
        allowed_metrics=frozenset({"ecommerce.gmv"}),
        allowed_tables=frozenset(),
        allowed_columns=frozenset(),
        allowed_department_ids=departments,
        sql_fallback_allowed=False,
    )


def _principal(
    *, user_id: str = "user-1", policy_version: int = 7, departments=None
) -> QueryPrincipal:
    return QueryPrincipal(
        auth=_auth(user_id),
        permissions=_permissions(
            policy_version=policy_version,
            departments=departments or frozenset({"dept-1"}),
        ),
    )


class _AuthorizationService:
    def __init__(self, *, allowed: bool, snapshot: PermissionSnapshot):
        self.allowed = allowed
        self.snapshot = snapshot
        self.calls = []

    async def authorize(self, auth, resource, action):
        self.calls.append((auth, resource, action))
        return self.allowed

    async def build_snapshot(self, auth):
        return self.snapshot


class _Redis:
    def __init__(self):
        self.values = {}
        self.ttls = {}

    async def set(self, key, value, ex=None):
        self.values[key] = value
        self.ttls[key] = ex

    async def get(self, key):
        return self.values.get(key)


class _EventRepository:
    async def first_sequence(self, request_id):
        return 1

    async def read_frames(self, request_id, after_sequence=0):
        if after_sequence >= 2:
            return []
        return [(2, 'id: request-1:2\ndata: {"type":"heartbeat"}\n\n')]


class InsightReportPermissionTest(unittest.IsolatedAsyncioTestCase):
    async def test_report_uses_independent_execute_permission(self):
        from app.security.dependencies import get_insight_report_principal

        service = _AuthorizationService(allowed=False, snapshot=_permissions())
        auth_dependency = get_args(
            inspect.signature(get_insight_report_principal)
            .parameters["auth"]
            .annotation
        )[1].dependency

        with self.assertRaises(HTTPException) as caught:
            await auth_dependency(_auth(), service)

        self.assertEqual(403, caught.exception.status_code)
        self.assertEqual("api:insight-report", service.calls[0][1])
        self.assertEqual("execute", service.calls[0][2])

    async def test_report_principal_rejects_empty_department_scope(self):
        from app.security.dependencies import get_insight_report_principal

        service = _AuthorizationService(
            allowed=True,
            snapshot=_permissions(departments=frozenset()),
        )

        with self.assertRaises(HTTPException) as caught:
            await get_insight_report_principal(_auth(), service)

        self.assertEqual(403, caught.exception.status_code)
        self.assertEqual("no_data_scope", caught.exception.detail["code"])


class InsightReportAccessRepositoryTest(unittest.IsolatedAsyncioTestCase):
    async def test_access_record_round_trip_uses_sse_ttl(self):
        from app.repositories.redis.insight_report_access_repository import (
            InsightReportAccess,
            InsightReportAccessRepository,
        )

        redis = _Redis()
        repository = InsightReportAccessRepository(
            redis,
            SimpleNamespace(event_ttl_seconds=123),
        )
        access = InsightReportAccess.from_principal(_principal())

        await repository.save("request-1", access)
        loaded = await repository.get("request-1")

        self.assertEqual(access, loaded)
        self.assertEqual({"dept-1"}, set(loaded.allowed_department_ids))
        self.assertEqual([123], list(redis.ttls.values()))


class InsightReportReplayTest(unittest.IsolatedAsyncioTestCase):
    async def _replay(self, principal, stored_principal=None):
        from app.api.routers.insight_report_router import (
            replay_insight_report_events_handler,
        )
        from app.repositories.redis.insight_report_access_repository import (
            InsightReportAccess,
        )

        access_repository = SimpleNamespace(
            get=lambda request_id: _return(
                InsightReportAccess.from_principal(stored_principal or _principal())
            )
        )
        return await replay_insight_report_events_handler(
            request_id="request-1",
            last_event_id="request-1:1",
            principal=principal,
            access_repository=access_repository,
            event_repository=_EventRepository(),
        )

    async def test_replay_rejects_non_owner(self):
        with self.assertRaises(HTTPException) as caught:
            await self._replay(_principal(user_id="user-2"))

        self.assertEqual(403, caught.exception.status_code)

    async def test_replay_rejects_changed_policy_and_department_scope(self):
        for principal in (
            _principal(policy_version=8),
            _principal(departments=frozenset({"dept-2"})),
        ):
            with self.subTest(principal=principal):
                with self.assertRaises(HTTPException) as caught:
                    await self._replay(principal)
                self.assertEqual(403, caught.exception.status_code)

    async def test_replay_streams_frames_when_access_is_unchanged(self):
        response = await self._replay(_principal())
        frames = [frame async for frame in response.body_iterator]

        self.assertEqual(1, len(frames))
        self.assertIn("request-1:2", frames[0])
        self.assertEqual("text/event-stream", response.media_type)


class InsightReportMigrationTest(unittest.TestCase):
    def test_migration_only_adds_idempotent_report_execute_policies(self):
        sql = (
            Path(__file__).parents[1]
            / "docker/mysql/migrations/20261028_17_insight_report_authz.sql"
        ).read_text(encoding="utf-8")

        self.assertIn("INSERT IGNORE INTO authz_policy", sql)
        self.assertIn("ROW_COUNT()", sql)
        self.assertEqual(2, sql.count("'api:insight-report'"))
        self.assertIn("'role:analyst'", sql)
        self.assertIn("'role:platform_admin'", sql)
        self.assertIn("'execute'", sql)
        self.assertNotIn("'api:query'", sql)
        self.assertNotIn("api:insight-report-template", sql)
        self.assertIn("IF(@insight_report_policy_rows > 0, 1, 0)", sql)


async def _return(value):
    return value


if __name__ == "__main__":
    unittest.main()
