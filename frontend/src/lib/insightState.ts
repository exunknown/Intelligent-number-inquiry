import type {
  InsightEvent,
  InsightPeriod,
  InsightReportGenerateRequest,
  InsightReportState,
  InsightReportVariables,
} from "../types/insight";

export function createInitialInsightState(): InsightReportState {
  return {
    running: false,
    progress: [],
    blocks: [],
    result: null,
    error: null,
  };
}

export function reduceInsightEvent(
  state: InsightReportState,
  event: InsightEvent,
): InsightReportState {
  switch (event.type) {
    case "progress":
      return {
        ...state,
        progress: [
          ...state.progress.filter((item) => item.step !== event.step),
          event,
        ],
      };
    case "analysis_block":
      const blocks = state.blocks.some(
        (item) => item.block_id === event.block_id,
      )
        ? state.blocks.map((item) =>
            item.block_id === event.block_id ? event : item,
          )
        : [...state.blocks, event];
      return {
        ...state,
        blocks: blocks.sort(
          (left, right) => left.display_order - right.display_order,
        ),
      };
    case "report_result":
      return { ...state, result: event, running: false };
    case "error":
      return { ...state, error: event, running: false };
    case "heartbeat":
      return state;
  }
}

function localIsoDate(value: Date) {
  const year = value.getFullYear();
  const month = String(value.getMonth() + 1).padStart(2, "0");
  const day = String(value.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

export function createDefaultInsightVariables(
  reference = new Date(),
): InsightReportVariables {
  const year = reference.getFullYear();
  const month = reference.getMonth();
  return {
    current_period: {
      start: localIsoDate(new Date(year, month - 1, 1)),
      end: localIsoDate(new Date(year, month, 0)),
    },
    comparison_period: {
      start: localIsoDate(new Date(year, month - 2, 1)),
      end: localIsoDate(new Date(year, month - 1, 0)),
    },
    filters: [],
    drill_dimensions: [],
  };
}

function validIsoDate(value: string) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const parsed = new Date(`${value}T00:00:00Z`);
  return (
    Number.isFinite(parsed.getTime()) &&
    parsed.toISOString().slice(0, 10) === value
  );
}

function validatePeriod(period: InsightPeriod, label: string) {
  if (!validIsoDate(period.start) || !validIsoDate(period.end)) {
    return `${label}日期格式不正确。`;
  }
  if (period.end < period.start) {
    return `${label}结束日期不能早于开始日期。`;
  }
  return null;
}

export function validateInsightRequest(
  request: Pick<InsightReportGenerateRequest, "metric_member" | "variables">,
) {
  if (!request.metric_member.trim()) return "请选择要分析的指标。";
  return (
    validatePeriod(request.variables.current_period, "本期") ??
    validatePeriod(request.variables.comparison_period, "基期")
  );
}

export type InsightEventCursor = {
  requestId: string | null;
  lastEventId: string | null;
  replayAttempted: boolean;
};

export function updateInsightEventCursor(
  cursor: InsightEventCursor,
  eventId: string,
) {
  const separator = eventId.lastIndexOf(":");
  if (separator <= 0 || separator >= eventId.length - 1) return cursor;
  return {
    ...cursor,
    requestId: eventId.slice(0, separator),
    lastEventId: eventId,
  };
}

export function canReplayInsight(cursor: InsightEventCursor, error: unknown) {
  const aborted = error instanceof DOMException && error.name === "AbortError";
  return Boolean(
    !aborted &&
      !cursor.replayAttempted &&
      cursor.requestId &&
      cursor.lastEventId,
  );
}
