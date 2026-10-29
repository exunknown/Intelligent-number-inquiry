import type { InsightEvent } from "../types/insight";

export function parseInsightSseChunk(chunk: string): {
  event: InsightEvent | null;
  eventId: string | null;
} {
  const eventId =
    chunk
      .split("\n")
      .find((line) => line.startsWith("id:"))
      ?.replace(/^id:\s?/, "")
      .trim() || null;
  const payload = chunk
    .split("\n")
    .filter((line) => line.startsWith("data:"))
    .map((line) => line.replace(/^data:\s?/, ""))
    .join("\n")
    .trim();

  if (!payload) return { event: null, eventId };
  try {
    return { event: JSON.parse(payload) as InsightEvent, eventId };
  } catch {
    return {
      event: {
        type: "error",
        code: "sse_parse_error",
        message: `无法解析后端事件：${payload}`,
        retryable: false,
      },
      eventId,
    };
  }
}
