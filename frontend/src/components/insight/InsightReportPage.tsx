import { CheckCircle2, FileSearch, LoaderCircle, RotateCcw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { listInsightCatalogMembers, streamInsightReport } from "../../lib/insightApi";
import {
  createDefaultInsightVariables,
  createInitialInsightState,
  reduceInsightEvent,
  validateInsightRequest,
} from "../../lib/insightState";
import type {
  InsightCatalogMember,
  InsightReportGenerateRequest,
  InsightReportVariables,
} from "../../types/insight";
import { AnalysisBlockView } from "./AnalysisBlockView";
import { InsightVariableForm } from "./InsightVariableForm";

const GMV_DRILL_PATH = [
  "ecommerce.region_name",
  "ecommerce.category",
  "ecommerce.brand",
];

export function InsightReportPage({
  onRunningChange,
}: {
  onRunningChange: (running: boolean) => void;
}) {
  const [members, setMembers] = useState<InsightCatalogMember[]>([]);
  const [catalogLoading, setCatalogLoading] = useState(true);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const [metricMember, setMetricMember] = useState("");
  const [templateId, setTemplateId] = useState<string | null>(null);
  const [variables, setVariables] = useState<InsightReportVariables>(() =>
    createDefaultInsightVariables(),
  );
  const [report, setReport] = useState(createInitialInsightState);
  const [validationError, setValidationError] = useState<string | null>(null);
  const [cancelled, setCancelled] = useState(false);
  const [replaying, setReplaying] = useState(false);
  const controllerRef = useRef<AbortController | null>(null);

  useEffect(() => {
    let active = true;
    void listInsightCatalogMembers()
      .then((response) => {
        if (!active) return;
        setMembers(response.items);
        const measures = response.items.filter((item) => item.member_type === "measure");
        setMetricMember(
          measures.some((item) => item.name === "ecommerce.gmv")
            ? "ecommerce.gmv"
            : measures[0]?.name ?? "",
        );
      })
      .catch((error: unknown) => {
        if (active) {
          setCatalogError(error instanceof Error ? error.message : "指标目录加载失败");
        }
      })
      .finally(() => {
        if (active) setCatalogLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    onRunningChange(report.running);
  }, [onRunningChange, report.running]);

  useEffect(() => {
    return () => {
      controllerRef.current?.abort();
      onRunningChange(false);
    };
  }, [onRunningChange]);

  const generate = async () => {
    if (report.running) return;
    const request: InsightReportGenerateRequest = {
      metric_member: metricMember,
      template_id: templateId,
      variables,
      save_report: false,
    };
    const error = validateInsightRequest(request);
    setValidationError(error);
    if (error) return;

    const controller = new AbortController();
    controllerRef.current = controller;
    setCancelled(false);
    setReplaying(false);
    setReport({ ...createInitialInsightState(), running: true });
    try {
      await streamInsightReport(request, {
        signal: controller.signal,
        onEvent: (event) => setReport((current) => reduceInsightEvent(current, event)),
        onReplayAttempt: () => setReplaying(true),
      });
      setReport((current) => {
        if (!current.running || current.result || current.error) return current;
        return {
          ...current,
          running: false,
          error: {
            type: "error",
            code: "insight_terminal_missing",
            message: "连接已结束，但未收到报告终态。",
            retryable: true,
          },
        };
      });
      setReplaying(false);
    } catch (error) {
      const aborted = error instanceof DOMException && error.name === "AbortError";
      if (!aborted) {
        setReport((current) => ({
          ...current,
          running: false,
          error: {
            type: "error",
            code: "insight_connection_failed",
            message: error instanceof Error ? error.message : "洞察报告生成失败",
            retryable: true,
          },
        }));
      }
    } finally {
      setReport((current) => ({ ...current, running: false }));
      setReplaying(false);
      if (controllerRef.current === controller) controllerRef.current = null;
    }
  };

  const stop = () => {
    controllerRef.current?.abort();
    setCancelled(true);
    setReplaying(false);
    setReport((current) => ({ ...current, running: false }));
  };

  const changeMetric = (value: string) => {
    setMetricMember(value);
    if (value !== "ecommerce.gmv" && templateId === "builtin.gmv.monthly") {
      setTemplateId(null);
      setVariables((current) => ({ ...current, drill_dimensions: [] }));
    }
    setValidationError(null);
  };

  const changeTemplate = (value: string | null) => {
    setTemplateId(value);
    setVariables((current) => ({
      ...current,
      drill_dimensions: value === "builtin.gmv.monthly" ? GMV_DRILL_PATH : [],
    }));
  };

  return (
    <section aria-label="洞察报告工作台" className="min-h-0 flex-1 overflow-hidden bg-canvas">
      <div className="grid h-full min-h-0 lg:grid-cols-[340px_minmax(0,1fr)]">
        <aside className="min-h-0 overflow-y-auto border-r border-ink/10 bg-paper">
          <InsightVariableForm
            members={members}
            catalogLoading={catalogLoading}
            catalogError={catalogError}
            metricMember={metricMember}
            templateId={templateId}
            variables={variables}
            running={report.running}
            validationError={validationError}
            onMetricChange={changeMetric}
            onTemplateChange={changeTemplate}
            onVariablesChange={setVariables}
            onSubmit={() => void generate()}
            onStop={stop}
          />
        </aside>

        <div className="min-h-0 overflow-y-auto bg-canvas">
          <div className="mx-auto w-full max-w-[1280px] px-4 py-5 lg:px-6 lg:py-6">
            <header className="flex flex-wrap items-center justify-between gap-3 border-b border-ink/10 pb-4">
              <div className="min-w-0">
                <h2 className="font-serif text-lg font-semibold text-ink">报告输出</h2>
                <p className="mt-1 break-all font-mono text-xs text-ink/65">{metricMember || "未选择指标"}</p>
              </div>
              {report.result && (
                <span className={`inline-flex items-center gap-1.5 text-xs font-medium ${report.result.status === "completed" ? "text-pine" : "text-amber"}`}>
                  <CheckCircle2 className="h-4 w-4" aria-hidden="true" />
                  {report.result.status === "completed" ? "报告已完成" : "报告部分完成"}
                </span>
              )}
            </header>

            {(report.progress.length > 0 || replaying) && (
              <div className="flex flex-wrap items-center gap-x-5 gap-y-2 border-b border-ink/10 py-3 text-xs text-ink/65" aria-live="polite">
                {report.progress.map((progress) => (
                  <span key={progress.step} className="inline-flex items-center gap-1.5">
                    {progress.status === "running" ? (
                      <LoaderCircle className="h-3.5 w-3.5 animate-spin text-cinnabar" aria-hidden="true" />
                    ) : (
                      <CheckCircle2 className={`h-3.5 w-3.5 ${progress.status === "error" ? "text-oxide" : "text-pine"}`} aria-hidden="true" />
                    )}
                    {progress.step}
                  </span>
                ))}
                {replaying && (
                  <span className="inline-flex items-center gap-1.5 text-cinnabar">
                    <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />正在重放已保留事件
                  </span>
                )}
              </div>
            )}

            {cancelled && (
              <p role="status" className="border-b border-ink/10 py-3 text-sm text-ink/65">已停止生成，已接收的分析块仍保留。</p>
            )}
            {report.error && (
              <div role="alert" className="mt-4 border-l-2 border-oxide bg-oxide/5 px-4 py-3">
                <p className="text-sm font-medium text-oxide">{report.error.message}</p>
                <p className="mt-1 font-mono text-xs text-oxide/75">{report.error.code}</p>
              </div>
            )}
            {report.result?.warnings.length ? (
              <div className="mt-4 border-l-2 border-amber bg-amber/5 px-4 py-3 text-xs leading-5 text-ink/70">
                {report.result.warnings.map((warning) => <p key={warning}>{warning}</p>)}
              </div>
            ) : null}

            <div className="mt-5 space-y-4" aria-live="polite" aria-busy={report.running}>
              {report.blocks.map((block) => <AnalysisBlockView key={block.block_id} block={block} />)}
              {report.blocks.length === 0 && !report.running && !report.error && (
                <div className="grid min-h-72 place-items-center text-center text-ink/65">
                  <div>
                    <FileSearch className="mx-auto h-8 w-8" aria-hidden="true" />
                    <p className="mt-3 text-sm">暂无分析结果</p>
                  </div>
                </div>
              )}
              {report.running && report.blocks.length === 0 && (
                <div className="grid min-h-72 place-items-center text-center text-sm text-ink/65" role="status">
                  <span className="inline-flex items-center gap-2"><LoaderCircle className="h-4 w-4 animate-spin text-cinnabar" aria-hidden="true" />正在生成分析块</span>
                </div>
              )}
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
