/** 独立洞察报告目录、生成 SSE 与一次性断线重放客户端。 */

import { getAccessToken } from "../auth/keycloak";
import type {
  InsightCatalogResponse,
  InsightEvent,
  InsightReportGenerateRequest,
} from "../types/insight";
import { parseInsightSseChunk } from "./insightSse";
import {
  canReplayInsight,
  updateInsightEventCursor,
  type InsightEventCursor,
} from "./insightState";

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL?.replace(/\/$/, "") ?? "";

export type InsightStreamOptions = {
  signal?: AbortSignal;
  onEvent: (event: InsightEvent) => void;
  onEventId?: (eventId: string) => void;
  onReplayAttempt?: () => void;
};

async function authorizedHeaders(json = false): Promise<HeadersInit> {
  return {
    Authorization: `Bearer ${await getAccessToken()}`,
    ...(json ? { "Content-Type": "application/json" } : {}),
  };
}

function ensureStreamResponse(response: Response, action: string) {
  if (!response.ok) {
    if (response.status === 401) throw new Error("登录已失效，请重新登录");
    if (response.status === 403) {
      throw new Error("没有洞察报告权限，或权限变化后已禁止重放");
    }
    if (response.status === 404) {
      throw new Error("洞察报告不可用，或重放事件已过期");
    }
    if (response.status === 409) {
      throw new Error("报告事件已断档，无法恢复本次生成");
    }
    throw new Error(`${action}：HTTP ${response.status}`);
  }
  if (!response.body) throw new Error("浏览器未返回可读取的流式响应。");
}

async function consumeInsightSse(
  response: Response,
  options: InsightStreamOptions,
) {
  const reader = response.body!.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";
  let cancelPromise: Promise<void> | undefined;
  const cancelReader = () => {
    cancelPromise ??= reader.cancel().catch(() => undefined);
  };
  options.signal?.addEventListener("abort", cancelReader, { once: true });

  const consumeChunk = (chunk: string) => {
    const parsed = parseInsightSseChunk(chunk);
    if (parsed.eventId) options.onEventId?.(parsed.eventId);
    if (parsed.event) options.onEvent(parsed.event);
  };

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const chunks = buffer.split(/\n\n/);
      buffer = chunks.pop() ?? "";
      chunks.forEach(consumeChunk);
    }
    if (options.signal?.aborted) {
      throw new DOMException("The operation was aborted.", "AbortError");
    }
    buffer += decoder.decode();
    if (buffer.trim()) consumeChunk(buffer);
  } finally {
    options.signal?.removeEventListener("abort", cancelReader);
    if (cancelPromise) await cancelPromise;
    else await reader.cancel().catch(() => undefined);
  }
}

async function generateInsightReport(
  request: InsightReportGenerateRequest,
  options: InsightStreamOptions,
) {
  const response = await fetch(`${API_BASE_URL}/api/insight-reports/generate`, {
    method: "POST",
    headers: {
      ...(await authorizedHeaders(true)),
      Accept: "text/event-stream",
    },
    body: JSON.stringify(request),
    signal: options.signal,
  });
  ensureStreamResponse(response, "洞察报告生成失败");
  await consumeInsightSse(response, options);
}

async function replayInsightReport(
  requestId: string,
  lastEventId: string,
  options: InsightStreamOptions,
) {
  const response = await fetch(
    `${API_BASE_URL}/api/insight-reports/events/${encodeURIComponent(requestId)}`,
    {
      headers: {
        ...(await authorizedHeaders()),
        "Last-Event-ID": lastEventId,
      },
      signal: options.signal,
    },
  );
  ensureStreamResponse(response, "洞察报告重放失败");
  await consumeInsightSse(response, options);
}

export async function streamInsightReport(
  request: InsightReportGenerateRequest,
  options: InsightStreamOptions,
) {
  let cursor: InsightEventCursor = {
    requestId: null,
    lastEventId: null,
    replayAttempted: false,
  };
  const streamOptions: InsightStreamOptions = {
    ...options,
    onEventId: (eventId) => {
      cursor = updateInsightEventCursor(cursor, eventId);
      options.onEventId?.(eventId);
    },
  };

  try {
    await generateInsightReport(request, streamOptions);
  } catch (error) {
    const { requestId, lastEventId } = cursor;
    if (!canReplayInsight(cursor, error) || !requestId || !lastEventId) {
      throw error;
    }
    cursor = { ...cursor, replayAttempted: true };
    options.onReplayAttempt?.();
    await replayInsightReport(requestId, lastEventId, streamOptions);
  }
}

export async function listInsightCatalogMembers(): Promise<InsightCatalogResponse> {
  const response = await fetch(`${API_BASE_URL}/api/metrics?member_type=all`, {
    headers: await authorizedHeaders(),
  });
  if (!response.ok) {
    if (response.status === 401) throw new Error("登录已失效，请重新登录");
    if (response.status === 403) throw new Error("没有读取指标目录的权限");
    throw new Error(`指标目录加载失败：HTTP ${response.status}`);
  }
  return (await response.json()) as InsightCatalogResponse;
}
