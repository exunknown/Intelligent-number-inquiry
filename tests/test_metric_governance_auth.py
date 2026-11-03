import inspect
import unittest
from types import SimpleNamespace
from typing import get_args
from unittest.mock import AsyncMock

from fastapi import HTTPException

from app.entities.auth import AuthContext
from app.services.authorization_service import AuthorizationUnavailableError


def _auth():
    return AuthContext(
        user_id="user-1",
        username="governor",
        roles=frozenset({"platform_admin"}),
        token_id=None,
        issued_at=0,
        expires_at=0,
    )


def _auth_dependency(handler):
    annotation = inspect.signature(handler).parameters["_auth"].annotation
    return get_args(annotation)[1].dependency


class MetricGovernanceAuthTest(unittest.IsolatedAsyncioTestCase):
    async def test_returns_503_when_authorization_is_unavailable(self):
        from app.api.routers.metric_candidate_router import metric_candidate_handler

        service = SimpleNamespace(
            authorize=AsyncMock(
                side_effect=AuthorizationUnavailableError("unavailable")
            )
        )
        with self.assertRaises(HTTPException) as context:
            await _auth_dependency(metric_candidate_handler)(_auth(), service)

        self.assertEqual(503, context.exception.status_code)

    async def test_rejects_missing_read_or_review_permission(self):
        from app.api.routers.metric_candidate_router import (
            metric_candidate_handler,
            metric_candidate_review_handler,
        )

        for handler, action in (
            (metric_candidate_handler, "read"),
            (metric_candidate_review_handler, "review"),
        ):
            with self.subTest(action=action):
                auth = _auth()
                service = SimpleNamespace(authorize=AsyncMock(return_value=False))

                with self.assertRaises(HTTPException) as context:
                    await _auth_dependency(handler)(auth, service)

                self.assertEqual(403, context.exception.status_code)
                service.authorize.assert_awaited_once_with(
                    auth, "api:metric-candidates", action
                )

    async def test_accepts_matching_governance_permission(self):
        from app.api.routers.metric_candidate_router import (
            metric_candidate_handler,
            metric_candidate_review_handler,
        )

        for handler, action in (
            (metric_candidate_handler, "read"),
            (metric_candidate_review_handler, "review"),
        ):
            with self.subTest(action=action):
                auth = _auth()
                service = SimpleNamespace(authorize=AsyncMock(return_value=True))

                result = await _auth_dependency(handler)(auth, service)

                self.assertIs(auth, result)
                service.authorize.assert_awaited_once_with(
                    auth, "api:metric-candidates", action
                )


if __name__ == "__main__":
    unittest.main()
