"""执行已通过校验的 Cube 查询，不感知 LangGraph 或 SSE。"""

from app.agent.metric_query import normalize_cube_result
from app.core.log import logger
from app.entities.metric_execution import MetricExecutionRequest, MetricExecutionResult


class MetricExecutionService:
    def __init__(self, cube_repository, cache_service=None):
        self.cube_repository = cube_repository
        self.cache_service = cache_service

    async def execute(self, request: MetricExecutionRequest) -> MetricExecutionResult:
        async def load_result() -> dict:
            options = {"budget": request.budget} if request.budget else {}
            response = await self.cube_repository.load(
                request.cube_query,
                request.principal.auth.user_id,
                request.principal.permissions.allowed_department_ids,
                request.principal.permissions.policy_version,
                **options,
            )
            return {
                "type": "result",
                "data": normalize_cube_result(response),
                "source": "metric",
                "verified": True,
                "warning": None,
            }

        if (
            self.cache_service is not None
            and request.metadata_release_version is not None
            and request.cacheable
        ):
            try:
                payload, _ = await self.cache_service.get_metric_result(
                    request.cube_query,
                    request.metadata_release_version,
                    request.principal.permissions,
                    request.principal.auth.user_id,
                    load_result,
                )
            except Exception:
                logger.warning("Metric result cache failed; falling back to Cube")
                payload = await load_result()
        else:
            if self.cache_service is not None and not request.cacheable:
                self._record_volatile_cache_skip()
            payload = await load_result()

        return MetricExecutionResult(
            data=payload["data"],
            cube_query=request.cube_query,
            verified=True,
        )

    def _record_volatile_cache_skip(self) -> None:
        metrics = getattr(self.cache_service, "metrics", None)
        if metrics is None:
            return
        try:
            metrics.record_cache("metric_result", "skipped", "volatile_query")
        except Exception:
            logger.warning("Metric cache skip metric failed; ignoring")
