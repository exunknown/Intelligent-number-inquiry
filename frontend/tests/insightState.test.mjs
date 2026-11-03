import assert from "node:assert/strict";
import test from "node:test";

import { parseInsightSseChunk } from "../src/lib/insightSse.ts";
import {
  formatInsightNumber,
  formatInsightPercent,
  trendBarWidth,
} from "../src/lib/insightDisplay.ts";
import {
  canReplayInsight,
  createDefaultInsightVariables,
  createInitialInsightState,
  reduceInsightEvent,
  updateInsightEventCursor,
  validateInsightRequest,
} from "../src/lib/insightState.ts";

test("SSE 解析保留标准事件 ID 并忽略协议注释", () => {
  const parsed = parseInsightSseChunk(
    ': protocol_version=1 request_id=request-1 timestamp=now\n' +
      "id: request-1:3\n" +
      'data: {"type":"analysis_block","block_id":"overview","block_type":"metric_overview","title":"指标概览","status":"success","data":{},"evidence_refs":[],"warnings":[]}\n',
  );

  assert.equal(parsed.eventId, "request-1:3");
  assert.equal(parsed.event.block_id, "overview");
});

test("SSE 解析支持多行 data，非法 JSON 转为稳定错误", () => {
  const parsed = parseInsightSseChunk(
    'data: {"type":"report_result",\n' +
      'data: "report_id":null,"status":"partial","warnings":[]}',
  );
  assert.equal(parsed.event.status, "partial");

  const invalid = parseInsightSseChunk("id: request-1:4\ndata: not-json");
  assert.equal(invalid.eventId, "request-1:4");
  assert.deepEqual(invalid.event, {
    type: "error",
    code: "sse_parse_error",
    message: "无法解析后端事件：not-json",
    retryable: false,
  });
});

test("报告状态按分析块 ID 替换并处理结果与错误终态", () => {
  const initial = { ...createInitialInsightState(), running: true };
  const progress = reduceInsightEvent(initial, {
    type: "progress",
    step: "加载洞察分析计划",
    status: "running",
  });
  const completedProgress = reduceInsightEvent(progress, {
    type: "progress",
    step: "加载洞察分析计划",
    status: "success",
  });
  assert.equal(completedProgress.progress.length, 1);
  assert.equal(completedProgress.progress[0].status, "success");

  const first = {
    type: "analysis_block",
    block_id: "overview",
    block_type: "metric_overview",
    title: "指标概览",
    status: "partial",
    data: { current: "100" },
    evidence_refs: [],
    warnings: ["待核对"],
  };
  const replacement = { ...first, status: "success", warnings: [] };
  const withBlocks = reduceInsightEvent(
    reduceInsightEvent(completedProgress, first),
    replacement,
  );
  assert.equal(withBlocks.blocks.length, 1);
  assert.equal(withBlocks.blocks[0].status, "success");

  const result = {
    type: "report_result",
    report_id: null,
    status: "partial",
    warnings: ["AI归纳暂不可用"],
  };
  const terminal = reduceInsightEvent(withBlocks, result);
  assert.equal(terminal.running, false);
  assert.equal(terminal.result, result);
  assert.equal(reduceInsightEvent(terminal, { type: "heartbeat" }), terminal);

  const error = {
    type: "error",
    code: "cube_timeout",
    message: "指标查询超时",
    retryable: true,
  };
  const failed = reduceInsightEvent(terminal, error);
  assert.equal(failed.running, false);
  assert.equal(failed.error, error);
});

test("分析块按显示序号稳定排序，重放同 ID 不重复或移动并列项", () => {
  const overview = {
    type: "analysis_block",
    block_id: "overview",
    block_type: "metric_overview",
    title: "指标概览",
    status: "success",
    display_order: 1,
    data: {},
    evidence_refs: [],
    warnings: [],
  };
  const graph = {
    ...overview,
    block_id: "graph",
    block_type: "knowledge_graph_context",
    title: "业务关系背景",
    display_order: 0,
  };
  const notes = {
    ...overview,
    block_id: "notes",
    block_type: "static_text",
    title: "口径说明",
  };

  let state = reduceInsightEvent(createInitialInsightState(), overview);
  state = reduceInsightEvent(state, graph);
  state = reduceInsightEvent(state, notes);
  assert.deepEqual(
    state.blocks.map((block) => block.block_id),
    ["graph", "overview", "notes"],
  );

  state = reduceInsightEvent(state, {
    ...overview,
    data: { current: "100" },
  });
  assert.deepEqual(
    state.blocks.map((block) => block.block_id),
    ["graph", "overview", "notes"],
  );
  assert.equal(state.blocks.length, 3);
  assert.equal(state.blocks[1].data.current, "100");
});

test("默认周期为上一个完整自然月及其前一自然月", () => {
  const variables = createDefaultInsightVariables(new Date(2026, 9, 29));

  assert.deepEqual(variables.current_period, {
    start: "2026-09-01",
    end: "2026-09-30",
  });
  assert.deepEqual(variables.comparison_period, {
    start: "2026-08-01",
    end: "2026-08-31",
  });
  assert.deepEqual(variables.filters, []);
  assert.deepEqual(variables.drill_dimensions, []);
});

test("报告请求在发送前校验指标与完整日期范围", () => {
  const variables = createDefaultInsightVariables(new Date(2026, 9, 29));
  assert.equal(
    validateInsightRequest({ metric_member: "ecommerce.gmv", variables }),
    null,
  );
  assert.equal(
    validateInsightRequest({ metric_member: "", variables }),
    "请选择要分析的指标。",
  );
  assert.equal(
    validateInsightRequest({
      metric_member: "ecommerce.gmv",
      variables: {
        ...variables,
        current_period: { start: "2026-10-01", end: "2026-09-30" },
      },
    }),
    "本期结束日期不能早于开始日期。",
  );
  assert.equal(
    validateInsightRequest({
      metric_member: "ecommerce.gmv",
      variables: {
        ...variables,
        comparison_period: { start: "2026-08-01", end: "2026-08-32" },
      },
    }),
    "基期日期格式不正确。",
  );
});

test("重放游标只接受完整事件 ID，且最多恢复一次", () => {
  const empty = { requestId: null, lastEventId: null, replayAttempted: false };
  assert.equal(updateInsightEventCursor(empty, "invalid"), empty);

  const cursor = updateInsightEventCursor(empty, "request-1:7");
  assert.deepEqual(cursor, {
    requestId: "request-1",
    lastEventId: "request-1:7",
    replayAttempted: false,
  });
  assert.equal(canReplayInsight(cursor, new Error("network")), true);
  assert.equal(
    canReplayInsight(cursor, new DOMException("aborted", "AbortError")),
    false,
  );
  assert.equal(
    canReplayInsight({ ...cursor, replayAttempted: true }, new Error("network")),
    false,
  );
  assert.equal(canReplayInsight(empty, new Error("network")), false);
});

test("报告数字、比例和趋势条宽保持稳定且可访问", () => {
  assert.equal(formatInsightNumber("12345.50"), "12,345.5");
  assert.equal(formatInsightNumber("未映射"), "未映射");
  assert.equal(formatInsightNumber(null), "—");
  assert.equal(formatInsightPercent("0.125"), "12.50%");
  assert.equal(formatInsightPercent(null), "—");
  assert.equal(trendBarWidth("-50", 100), 50);
  assert.equal(trendBarWidth("200", 100), 100);
  assert.equal(trendBarWidth("0", 0), 0);
});
