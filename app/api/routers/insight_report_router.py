"""独立洞察报告生成与安全重放接口。"""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException
from starlette.responses import StreamingResponse

from app.api.dependencies import (
    get_insight_report_access_repository,
    get_insight_report_service,
    get_sse_event_repository,
)
from app.api.schemas.insight_report_schema import InsightReportGenerateSchema
from app.conf.app_config import app_config
from app.core.context import request_id_ctx_var
from app.core.query_errors import QueryExecutionError
from app.core.resource_governance import get_resource_admission
from app.entities.auth import QueryPrincipal
from app.repositories.redis.insight_report_access_repository import (
    InsightReportAccess,
    InsightReportAccessRepository,
)
from app.repositories.redis.sse_event_repository import SSEEventRepository
from app.security.dependencies import get_insight_report_principal
from app.services.insight_report_service import InsightReportService
from app.services.insight_report_stream import InsightReportStream

insight_report_router = APIRouter()


async def require_insight_report_enabled() -> None:
    """功能关闭时在任何认证或存储依赖之前隐藏报告接口。"""

    if not app_config.insight_report.enabled:
        raise HTTPException(status_code=404, detail="insight report not found")


def _after_sequence(request_id: str, last_event_id: str | None) -> int:
    if not last_event_id:
        return 0
    event_request_id, separator, sequence = last_event_id.rpartition(":")
    if not separator or event_request_id != request_id:
        raise HTTPException(status_code=400, detail="invalid Last-Event-ID")
    try:
        value = int(sequence)
    except ValueError as error:
        raise HTTPException(status_code=400, detail="invalid Last-Event-ID") from error
    if value < 0:
        raise HTTPException(status_code=400, detail="invalid Last-Event-ID")
    return value


def _stream_response(stream) -> StreamingResponse:
    return StreamingResponse(
        stream,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@insight_report_router.post("/api/insight-reports/generate")
async def generate_insight_report_handler(
    report: InsightReportGenerateSchema,
    enabled: Annotated[None, Depends(require_insight_report_enabled)] = None,
    insight_report_service: Annotated[
        InsightReportService, Depends(get_insight_report_service)
    ] = None,
    principal: Annotated[QueryPrincipal, Depends(get_insight_report_principal)] = None,
    event_repository: Annotated[
        SSEEventRepository, Depends(get_sse_event_repository)
    ] = None,
    access_repository: Annotated[
        InsightReportAccessRepository, Depends(get_insight_report_access_repository)
    ] = None,
):
    """执行独立分析计划并流式返回经验证的分析块。"""

    try:
        lease = await get_resource_admission().acquire(principal.auth.user_id)
    except QueryExecutionError as error:
        status_code = (
            429
            if error.code
            in {
                "rate_limited",
                "capacity_exhausted",
                "user_capacity_exhausted",
            }
            else 400
        )
        raise HTTPException(status_code=status_code, detail=error.message) from error

    request_id = request_id_ctx_var.get()
    report_stream = InsightReportStream(
        request_id,
        repository=event_repository,
        access_repository=access_repository,
        access=InsightReportAccess.from_principal(principal),
    )

    async def stream_events():
        events = insight_report_service.generate(
            report.to_domain(),
            principal,
            request_id,
        ).__aiter__()
        pending_event = None
        try:
            pending_event = asyncio.create_task(events.__anext__())
            while True:
                done, _ = await asyncio.wait(
                    {pending_event},
                    timeout=report_stream.heartbeat_seconds,
                )
                if not done:
                    heartbeat = await report_stream.heartbeat()
                    if heartbeat is not None:
                        yield heartbeat
                    continue
                try:
                    payload = pending_event.result()
                except StopAsyncIteration:
                    pending_event = None
                    break
                pending_event = None
                frame = await report_stream.serialize(payload)
                if frame is not None:
                    yield frame
                pending_event = asyncio.create_task(events.__anext__())
        finally:
            if pending_event is not None:
                pending_event.cancel()
                await asyncio.gather(pending_event, return_exceptions=True)
            await events.aclose()
            await lease.release()

    return _stream_response(stream_events())


@insight_report_router.get("/api/insight-reports/events/{request_id}")
async def replay_insight_report_events_handler(
    request_id: str,
    enabled: Annotated[None, Depends(require_insight_report_enabled)] = None,
    principal: Annotated[QueryPrincipal, Depends(get_insight_report_principal)] = None,
    access_repository: Annotated[
        InsightReportAccessRepository, Depends(get_insight_report_access_repository)
    ] = None,
    event_repository: Annotated[
        SSEEventRepository, Depends(get_sse_event_repository)
    ] = None,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
):
    """仅向归属和当前权限快照均未变化的用户重放报告帧。"""

    access = await access_repository.get(request_id)
    if access is None:
        raise HTTPException(status_code=404, detail="insight report events not found")
    if not access.matches(principal):
        raise HTTPException(status_code=403, detail="insight report access denied")
    after_sequence = _after_sequence(request_id, last_event_id)
    earliest_sequence = await event_repository.first_sequence(request_id)
    if earliest_sequence is None:
        raise HTTPException(status_code=404, detail="insight report events expired")
    if after_sequence < earliest_sequence - 1:
        raise HTTPException(status_code=409, detail="sse_replay_gap")
    frames = await event_repository.read_frames(request_id, after_sequence)
    if not frames:
        raise HTTPException(status_code=404, detail="insight report events expired")

    async def stream():
        for _, frame in frames:
            yield frame

    return _stream_response(stream())
