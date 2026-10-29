import json
import unittest

from app.services.insight_report_stream import InsightReportStream
from app.services.sse_frames import serialize_sse_event


class _Repository:
    def __init__(self, error=None):
        self.error = error
        self.frames = []

    async def append_frame(self, request_id, sequence, frame):
        if self.error is not None:
            raise self.error
        self.frames.append((request_id, sequence, frame))


class SSEFramesTest(unittest.TestCase):
    def test_shared_frame_preserves_legacy_protocol_shape(self):
        frame = serialize_sse_event(
            {"type": "progress", "message": "中文"},
            "request-1",
            3,
        )

        lines = frame.splitlines()
        self.assertTrue(
            lines[0].startswith(": protocol_version=1 request_id=request-1 timestamp=")
        )
        self.assertEqual("id: request-1:3", lines[1])
        self.assertEqual(
            {"type": "progress", "message": "中文"},
            json.loads(lines[2].removeprefix("data: ")),
        )
        self.assertTrue(frame.endswith("\n\n"))


class InsightReportStreamTest(unittest.IsolatedAsyncioTestCase):
    async def test_serialize_increments_sequence_and_persists_frame(self):
        repository = _Repository()
        stream = InsightReportStream(
            "request-1",
            repository=repository,
            heartbeat_seconds=12.5,
        )

        frame = await stream.serialize({"type": "progress", "status": "running"})

        self.assertIn("id: request-1:1\n", frame)
        self.assertEqual([("request-1", 1, frame)], repository.frames)
        self.assertEqual(1, stream.sequence)
        self.assertEqual(12.5, stream.heartbeat_seconds)

    async def test_duplicate_terminal_is_not_emitted_or_persisted(self):
        repository = _Repository()
        stream = InsightReportStream("request-1", repository=repository)

        terminal = await stream.serialize(
            {"type": "report_result", "status": "completed"}
        )
        duplicate = await stream.serialize({"type": "error", "code": "internal_error"})

        self.assertIsNotNone(terminal)
        self.assertIsNone(duplicate)
        self.assertEqual(1, stream.sequence)
        self.assertEqual(1, len(repository.frames))

    async def test_heartbeat_is_serialized_and_stops_after_terminal(self):
        stream = InsightReportStream("request-1")

        heartbeat = await stream.heartbeat()
        await stream.serialize({"type": "report_result", "status": "partial"})
        after_terminal = await stream.heartbeat()

        self.assertIn('"type": "heartbeat"', heartbeat)
        self.assertIsNone(after_terminal)

    async def test_persistence_failure_does_not_drop_frame(self):
        repository = _Repository(error=RuntimeError("redis unavailable"))
        stream = InsightReportStream("request-1", repository=repository)

        frame = await stream.serialize({"type": "progress"})

        self.assertIn("id: request-1:1\n", frame)


if __name__ == "__main__":
    unittest.main()
