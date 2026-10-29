"""洞察报告 SSE 序号、心跳、持久化与终态控制。"""

from app.conf.app_config import app_config
from app.core.log import logger
from app.services.sse_frames import serialize_sse_event

_TERMINAL_TYPES = {"report_result", "error", "cancelled"}


class InsightReportStream:
    def __init__(
        self,
        request_id: str,
        repository=None,
        heartbeat_seconds: float | None = None,
        access_repository=None,
        access=None,
    ):
        self.request_id = request_id
        self.repository = repository
        self.access_repository = access_repository
        self.access = access
        self.access_saved = False
        self.heartbeat_seconds = (
            app_config.sse.heartbeat_seconds
            if heartbeat_seconds is None
            else heartbeat_seconds
        )
        self.sequence = 0
        self.terminal_sent = False

    async def serialize(self, payload: dict) -> str | None:
        event_type = payload.get("type")
        if self.terminal_sent and event_type == "heartbeat":
            return None
        if self.terminal_sent and event_type in _TERMINAL_TYPES:
            logger.warning(
                "忽略重复洞察 SSE 终态 request_id={} event_type={}",
                self.request_id,
                event_type,
            )
            return None
        if not self.access_saved:
            self.access_saved = True
            if self.access_repository is not None and self.access is not None:
                try:
                    await self.access_repository.save(self.request_id, self.access)
                except Exception:
                    logger.warning(
                        "Failed to persist insight report access request_id={}",
                        self.request_id,
                    )
        if event_type in _TERMINAL_TYPES:
            self.terminal_sent = True
        self.sequence += 1
        frame = serialize_sse_event(payload, self.request_id, self.sequence)
        if self.repository is not None:
            try:
                await self.repository.append_frame(
                    self.request_id,
                    self.sequence,
                    frame,
                )
            except Exception:
                logger.warning(
                    "Failed to persist insight SSE event request_id={} sequence={}",
                    self.request_id,
                    self.sequence,
                )
        return frame

    async def heartbeat(self) -> str | None:
        return await self.serialize({"type": "heartbeat"})
