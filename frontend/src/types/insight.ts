/** 独立洞察报告协议，不复用智能问数 AgentEvent。 */

export type InsightBlockStatus = "success" | "partial" | "error";

export type InsightBlockType =
  | "metric_overview"
  | "trend"
  | "structure_contribution"
  | "change_contribution"
  | "drilldown"
  | "knowledge_graph_context"
  | "ai_summary"
  | "static_text";

export type InsightProgressEvent = {
  type: "progress";
  step: string;
  status: "running" | "success" | "error";
  message?: string;
};

export type AnalysisBlockEvent = {
  type: "analysis_block";
  block_id: string;
  block_type: InsightBlockType;
  title: string;
  status: InsightBlockStatus;
  display_order: number;
  data: Record<string, unknown>;
  evidence_refs: string[];
  warnings: string[];
};

export type ReportResultEvent = {
  type: "report_result";
  report_id: string | null;
  status: "completed" | "partial";
  warnings: string[];
};

export type InsightErrorEvent = {
  type: "error";
  code: string;
  message: string;
  retryable: boolean;
};

export type InsightEvent =
  | InsightProgressEvent
  | AnalysisBlockEvent
  | ReportResultEvent
  | InsightErrorEvent
  | { type: "heartbeat" };

export type InsightReportState = {
  running: boolean;
  progress: InsightProgressEvent[];
  blocks: AnalysisBlockEvent[];
  result: ReportResultEvent | null;
  error: InsightErrorEvent | null;
};

export type InsightPeriod = {
  start: string;
  end: string;
};

export type InsightFilterOperator =
  | "equals"
  | "not_equals"
  | "contains"
  | "not_contains"
  | "greater_than"
  | "greater_than_or_equal"
  | "less_than"
  | "less_than_or_equal"
  | "is_set"
  | "is_not_set";

export type InsightFilter = {
  member: string;
  operator: InsightFilterOperator;
  values?: Array<string | number>;
};

export type InsightReportVariables = {
  current_period: InsightPeriod;
  comparison_period: InsightPeriod;
  filters: InsightFilter[];
  drill_dimensions: string[];
};

export type InsightReportGenerateRequest = {
  metric_member: string;
  template_id: string | null;
  variables: InsightReportVariables;
  save_report: boolean;
};

export type InsightCatalogMember = {
  name: string;
  cube_name: string;
  member_type: "measure" | "dimension" | "time_dimension";
  data_type: string;
  title: string;
  description: string;
  aliases: string[];
  ai_context: string;
  source_column_id: string | null;
  filterable: boolean;
};

export type InsightCatalogResponse = {
  items: InsightCatalogMember[];
  total: number;
};
