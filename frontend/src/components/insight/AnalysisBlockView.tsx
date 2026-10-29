import {
  ChartNoAxesCombined,
  FileText,
  Gauge,
  GitBranch,
  ListTree,
  Network,
  Sparkles,
} from "lucide-react";
import { formatInsightNumber, formatInsightPercent } from "../../lib/insightDisplay";
import type { AnalysisBlockEvent, InsightBlockType } from "../../types/insight";
import { ContributionTable } from "./ContributionTable";
import { TrendBlock } from "./TrendBlock";

const blockIcons: Record<InsightBlockType, typeof Gauge> = {
  metric_overview: Gauge,
  trend: ChartNoAxesCombined,
  structure_contribution: ListTree,
  change_contribution: ListTree,
  drilldown: GitBranch,
  knowledge_graph_context: Network,
  ai_summary: Sparkles,
  static_text: FileText,
};

const stopReasons: Record<string, string> = {
  max_depth_reached: "已到模板最大下钻深度",
  no_expansion_member: "没有可继续展开的 Top 贡献成员",
  truncated: "维度结果达到返回上限，已停止下钻",
  reconciliation_failed: "当前层未完成对账，已停止下钻",
  query_budget_exhausted: "查询预算已用尽",
  query_failed: "下钻查询失败",
};

function MetricOverview({ data }: { data: Record<string, unknown> }) {
  const items = [
    ["本期", formatInsightNumber(data.current)],
    ["基期", formatInsightNumber(data.baseline)],
    ["变化额", formatInsightNumber(data.change)],
    ["变化率", formatInsightPercent(data.change_rate)],
  ];
  return (
    <dl className="grid grid-cols-2 xl:grid-cols-4">
      {items.map(([label, value], index) => (
        <div key={label} className={`px-4 py-4 ${index > 0 ? "border-l border-ink/10" : ""} ${index === 2 ? "max-xl:border-l-0 max-xl:border-t" : ""} ${index === 3 ? "max-xl:border-t" : ""}`}>
          <dt className="text-xs text-ink/65">{label}</dt>
          <dd className="mt-1.5 break-words font-mono text-xl font-semibold tabular-nums text-ink">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function Drilldown({ data }: { data: Record<string, unknown> }) {
  const levels = Array.isArray(data.levels) ? data.levels : [];
  return (
    <div>
      {levels.map((level, index) => {
        const item = level as Record<string, unknown>;
        const path = Array.isArray(item.path) ? item.path : [];
        return (
          <section key={index} className="border-b border-ink/10 last:border-0" aria-label={`下钻层级 ${index + 1}`}>
            <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3 text-xs">
              <span className="font-semibold text-ink">第 {index + 1} 层</span>
              <span className="break-all font-mono text-ink/65">{path.join(" / ") || String(item.dimension ?? "")}</span>
            </div>
            <ContributionTable data={item} />
          </section>
        );
      })}
      <p className="bg-paper px-4 py-3 text-xs text-ink/65">
        {stopReasons[String(data.stop_reason)] ?? String(data.stop_reason ?? "下钻已结束")}
      </p>
    </div>
  );
}

function KnowledgeGraph({ data }: { data: Record<string, unknown> }) {
  const nodes = Array.isArray(data.nodes) ? data.nodes : [];
  const edges = Array.isArray(data.edges) ? data.edges : [];
  return (
    <div className="grid gap-4 px-4 py-4 lg:grid-cols-2">
      <div>
        <h4 className="text-xs font-semibold text-ink/65">关联对象（{nodes.length}）</h4>
        <ul className="mt-2 space-y-1.5 text-sm text-ink/80">
          {nodes.slice(0, 8).map((node, index) => {
            const item = node as Record<string, unknown>;
            return <li key={index} className="break-words">{String(item.title ?? item.name ?? item.node_id ?? "未知对象")}</li>;
          })}
          {nodes.length === 0 && <li className="text-ink/65">暂无图谱关联对象</li>}
        </ul>
      </div>
      <div>
        <h4 className="text-xs font-semibold text-ink/65">关联关系（{edges.length}）</h4>
        <ul className="mt-2 space-y-1.5 text-xs text-ink/65">
          {edges.slice(0, 8).map((edge, index) => {
            const item = edge as Record<string, unknown>;
            return <li key={index} className="break-words">{String(item.edge_type ?? "关联")}：{String(item.source_node_id ?? "")} / {String(item.target_node_id ?? "")}</li>;
          })}
          {edges.length === 0 && <li className="text-ink/65">暂无图谱关系，不能据此推断原因</li>}
        </ul>
      </div>
      <p className="text-xs text-ink/65 lg:col-span-2">图谱快照：{String(data.graph_snapshot_version ?? "—")}</p>
    </div>
  );
}

function AiSummary({ data }: { data: Record<string, unknown> }) {
  const claims = Array.isArray(data.claims) ? data.claims : [];
  return (
    <div className="space-y-4 px-4 py-4">
      {claims.length === 0 && <p className="text-sm text-ink/65">暂无通过证据校验的归纳</p>}
      {claims.map((claim, index) => {
        const item = claim as Record<string, unknown>;
        const refs = Array.isArray(item.evidence_refs) ? item.evidence_refs : [];
        return (
          <article key={index} className="max-w-[80ch]">
            <p className="text-sm leading-7 text-ink">{String(item.text ?? "")}</p>
            {refs.length > 0 && (
              <p className="mt-1 break-all font-mono text-[11px] text-ink/65">证据：{refs.join("、")}</p>
            )}
          </article>
        );
      })}
    </div>
  );
}

function BlockContent({ block }: { block: AnalysisBlockEvent }) {
  switch (block.block_type) {
    case "metric_overview":
      return <MetricOverview data={block.data} />;
    case "trend":
      return <TrendBlock data={block.data} />;
    case "structure_contribution":
    case "change_contribution":
      return <ContributionTable data={block.data} mode={block.block_type} />;
    case "drilldown":
      return <Drilldown data={block.data} />;
    case "knowledge_graph_context":
      return <KnowledgeGraph data={block.data} />;
    case "ai_summary":
      return <AiSummary data={block.data} />;
    case "static_text":
      return <p className="px-4 py-4 text-sm leading-7 text-ink/75">{String(block.data.text ?? block.data.content ?? "")}</p>;
  }
}

export function AnalysisBlockView({ block }: { block: AnalysisBlockEvent }) {
  const Icon = blockIcons[block.block_type];
  const statusLabel = block.status === "success" ? "已完成" : block.status === "partial" ? "部分完成" : "未完成";
  return (
    <section className="overflow-hidden rounded-md border border-ink/10 bg-white shadow-line" aria-labelledby={`${block.block_id}-title`}>
      <header className="flex flex-wrap items-start justify-between gap-3 border-b border-ink/10 px-4 py-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <Icon className="h-4 w-4 shrink-0 text-cinnabar" aria-hidden="true" />
            <h3 id={`${block.block_id}-title`} className="font-serif text-base font-semibold text-ink">{block.title}</h3>
          </div>
          {block.warnings.length > 0 && (
            <div className="mt-2 space-y-1 text-xs leading-5 text-oxide" role="status">
              {block.warnings.map((warning) => <p key={warning}>{warning}</p>)}
            </div>
          )}
        </div>
        <span className={`inline-flex shrink-0 items-center rounded-full px-2.5 py-1 text-xs font-medium ${block.status === "success" ? "bg-pine/10 text-pine" : block.status === "partial" ? "bg-amber/10 text-amber" : "bg-oxide/10 text-oxide"}`}>
          {statusLabel}
        </span>
      </header>
      <BlockContent block={block} />
      {block.evidence_refs.length > 0 && (
        <footer className="break-all border-t border-ink/10 bg-paper px-4 py-2 font-mono text-[11px] leading-5 text-ink/65">
          证据：{block.evidence_refs.join("、")}
        </footer>
      )}
    </section>
  );
}
