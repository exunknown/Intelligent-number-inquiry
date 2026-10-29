import unittest
from unittest.mock import patch

from app.entities.auth import AuthContext, PermissionSnapshot, QueryPrincipal
from app.entities.metric_execution import MetricExecutionRequest
from app.services.metric_execution_service import MetricExecutionService


class _FakeCubeRepository:
    def __init__(self, response=None, error=None):
        self.response = response or {"data": [{"ecommerce.gmv": "123.45"}]}
        self.error = error
        self.calls = []

    async def load(
        self,
        query,
        user_id,
        department_ids,
        policy_version,
        **kwargs,
    ):
        self.calls.append((query, user_id, department_ids, policy_version, kwargs))
        if self.error is not None:
            raise self.error
        return self.response


class _FakeMetrics:
    def __init__(self):
        self.calls = []

    def record_cache(self, *args):
        self.calls.append(args)


class _FakeCacheService:
    def __init__(self, payload=None, error=None):
        self.payload = payload
        self.error = error
        self.metrics = _FakeMetrics()
        self.calls = []

    async def get_metric_result(
        self,
        cube_query,
        metadata_release_version,
        permissions,
        user_id,
        loader,
    ):
        self.calls.append((cube_query, metadata_release_version, permissions, user_id))
        if self.error is not None:
            raise self.error
        if self.payload is not None:
            return self.payload, True
        return await loader(), False


def _principal():
    return QueryPrincipal(
        auth=AuthContext(
            user_id="user-1",
            username="analyst",
            roles=frozenset({"analyst"}),
            token_id=None,
            issued_at=0,
            expires_at=0,
        ),
        permissions=PermissionSnapshot(
            policy_version=7,
            allowed_metrics=frozenset({"ecommerce.gmv"}),
            allowed_tables=frozenset(),
            allowed_columns=frozenset(),
            allowed_department_ids=frozenset({"D001"}),
            sql_fallback_allowed=False,
        ),
    )


def _request(cube_repository, **overrides):
    values = {
        "cube_query": {"measures": ["ecommerce.gmv"]},
        "principal": _principal(),
        "metadata_release_version": "release-1",
        "cacheable": True,
    }
    values.update(overrides)
    return MetricExecutionRequest(**values)


def _result_payload(value="123.45"):
    return {
        "type": "result",
        "data": [{"ecommerce.gmv": value}],
        "source": "metric",
        "verified": True,
        "warning": None,
    }


class MetricExecutionServiceTest(unittest.IsolatedAsyncioTestCase):
    async def test_dependency_factory_builds_shared_service(self):
        from app.api.dependencies import get_metric_execution_service

        cube_repository = _FakeCubeRepository()
        cache_service = _FakeCacheService()

        service = await get_metric_execution_service(
            cube_repository=cube_repository,
            cache_service=cache_service,
        )

        self.assertIs(cube_repository, service.cube_repository)
        self.assertIs(cache_service, service.cache_service)

    async def test_loads_with_real_principal_and_skips_volatile_cache(self):
        cube_repository = _FakeCubeRepository()
        cache_service = _FakeCacheService()
        budget = object()
        service = MetricExecutionService(cube_repository, cache_service)

        result = await service.execute(
            _request(cube_repository, cacheable=False, budget=budget)
        )

        self.assertEqual([{"ecommerce.gmv": "123.45"}], result.data)
        self.assertTrue(result.verified)
        self.assertEqual([], cache_service.calls)
        self.assertEqual(1, len(cube_repository.calls))
        _, user_id, department_ids, policy_version, options = cube_repository.calls[0]
        self.assertEqual("user-1", user_id)
        self.assertEqual(frozenset({"D001"}), department_ids)
        self.assertEqual(7, policy_version)
        self.assertEqual({"budget": budget}, options)
        self.assertEqual(
            [("metric_result", "skipped", "volatile_query")],
            cache_service.metrics.calls,
        )

    async def test_uses_cached_verified_result_without_calling_cube(self):
        cube_repository = _FakeCubeRepository()
        cache_service = _FakeCacheService(payload=_result_payload("cached"))
        service = MetricExecutionService(cube_repository, cache_service)

        result = await service.execute(_request(cube_repository))

        self.assertEqual([{"ecommerce.gmv": "cached"}], result.data)
        self.assertEqual([], cube_repository.calls)
        self.assertEqual(1, len(cache_service.calls))

    async def test_cache_failure_falls_back_to_cube(self):
        cube_repository = _FakeCubeRepository()
        cache_service = _FakeCacheService(error=RuntimeError("cache unavailable"))
        service = MetricExecutionService(cube_repository, cache_service)

        with patch("app.services.metric_execution_service.logger") as logger:
            result = await service.execute(_request(cube_repository))

        self.assertEqual([{"ecommerce.gmv": "123.45"}], result.data)
        self.assertEqual(1, len(cube_repository.calls))
        logger.warning.assert_called_once()

    async def test_missing_release_version_bypasses_cache(self):
        cube_repository = _FakeCubeRepository()
        cache_service = _FakeCacheService()
        service = MetricExecutionService(cube_repository, cache_service)

        await service.execute(_request(cube_repository, metadata_release_version=None))

        self.assertEqual([], cache_service.calls)
        self.assertEqual(1, len(cube_repository.calls))


if __name__ == "__main__":
    unittest.main()
