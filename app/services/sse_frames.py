"""问数与洞察报告共用的 SSE 帧格式。"""

import json
from datetime import datetime, timezone


def serialize_sse_event(payload: dict, request_id: str, sequence: int) -> str:
    timestamp = datetime.now(timezone.utc).isoformat()
    metadata = f": protocol_version=1 request_id={request_id} timestamp={timestamp}\n"
    return (
        f"{metadata}id: {request_id}:{sequence}\n"
        f"data: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"
    )
