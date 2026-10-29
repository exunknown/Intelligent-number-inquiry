import { Play, Plus, Square, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import type {
  InsightCatalogMember,
  InsightFilter,
  InsightFilterOperator,
  InsightReportVariables,
} from "../../types/insight";

const GMV_TEMPLATE = "builtin.gmv.monthly";
const GMV_DRILL_PATH = [
  "ecommerce.region_name",
  "ecommerce.category",
  "ecommerce.brand",
];

const operatorOptions: Array<[InsightFilterOperator, string]> = [
  ["equals", "等于"],
  ["not_equals", "不等于"],
  ["contains", "包含"],
  ["not_contains", "不包含"],
  ["greater_than", "大于"],
  ["greater_than_or_equal", "大于等于"],
  ["less_than", "小于"],
  ["less_than_or_equal", "小于等于"],
  ["is_set", "有值"],
  ["is_not_set", "无值"],
];

function parseFilterValues(text: string, operator: InsightFilterOperator) {
  const numeric = operator.startsWith("greater_than") || operator.startsWith("less_than");
  const values = text
    .split(/[,，]/)
    .map((value) => value.trim())
    .filter(Boolean)
    .map((value) => {
      if (!numeric || value.trim() === "" || !Number.isFinite(Number(value))) {
        return value;
      }
      return Number(value);
    });
  return values.length > 0 ? values : undefined;
}

function FilterValuesInput({
  filter,
  onChange,
}: {
  filter: InsightFilter;
  onChange: (filter: InsightFilter) => void;
}) {
  const [text, setText] = useState(filter.values?.join(",") ?? "");
  const noValues = filter.operator === "is_set" || filter.operator === "is_not_set";
  useEffect(() => {
    setText(filter.values?.join(",") ?? "");
  }, [filter.values]);

  if (noValues) return null;
  return (
    <input
      value={text}
      onChange={(event) => setText(event.target.value)}
      onBlur={() => onChange({ ...filter, values: parseFilterValues(text, filter.operator) })}
      aria-label="过滤值"
      placeholder="多个值用逗号分隔"
      className="h-10 w-full border border-ink/15 bg-white px-3 text-sm text-ink outline-none placeholder:text-ink/35 focus:border-cinnabar focus:ring-2 focus:ring-cinnabar/15"
    />
  );
}

export function InsightVariableForm({
  members,
  catalogLoading,
  catalogError,
  metricMember,
  templateId,
  variables,
  running,
  validationError,
  onMetricChange,
  onTemplateChange,
  onVariablesChange,
  onSubmit,
  onStop,
}: {
  members: InsightCatalogMember[];
  catalogLoading: boolean;
  catalogError: string | null;
  metricMember: string;
  templateId: string | null;
  variables: InsightReportVariables;
  running: boolean;
  validationError: string | null;
  onMetricChange: (value: string) => void;
  onTemplateChange: (value: string | null) => void;
  onVariablesChange: (value: InsightReportVariables) => void;
  onSubmit: () => void;
  onStop: () => void;
}) {
  const measures = members.filter((member) => member.member_type === "measure");
  const dimensions = members.filter(
    (member) => member.member_type === "dimension" && member.filterable,
  );
  const gmvTemplate = templateId === GMV_TEMPLATE;
  const selectedDimensions = gmvTemplate
    ? GMV_DRILL_PATH
    : variables.drill_dimensions;

  const updatePeriod = (
    key: "current_period" | "comparison_period",
    field: "start" | "end",
    value: string,
  ) => {
    onVariablesChange({
      ...variables,
      [key]: { ...variables[key], [field]: value },
    });
  };

  const updateFilter = (index: number, filter: InsightFilter) => {
    onVariablesChange({
      ...variables,
      filters: variables.filters.map((item, itemIndex) =>
        itemIndex === index ? filter : item,
      ),
    });
  };

  return (
    <form
      className="flex min-h-full flex-col"
      onSubmit={(event) => {
        event.preventDefault();
        onSubmit();
      }}
    >
      <div className="border-b border-ink/10 px-5 py-4">
        <h2 className="font-serif text-base font-semibold text-ink">报告变量</h2>
      </div>
      <div className="flex-1 space-y-5 px-5 py-5">
        <div>
          <label htmlFor="insight-metric" className="mb-1.5 block text-xs font-medium text-ink/65">指标</label>
          <select
            id="insight-metric"
            value={metricMember}
            disabled={running || catalogLoading || measures.length === 0}
            onChange={(event) => onMetricChange(event.target.value)}
            className="h-10 w-full border border-ink/15 bg-white px-3 text-sm text-ink outline-none focus:border-cinnabar focus:ring-2 focus:ring-cinnabar/15 disabled:bg-ink/5"
          >
            {measures.length === 0 && <option value="">暂无可用指标</option>}
            {measures.map((member) => (
              <option key={member.name} value={member.name}>{member.title}（{member.name}）</option>
            ))}
          </select>
          {catalogError && <p role="alert" className="mt-2 text-xs leading-5 text-oxide">{catalogError}</p>}
        </div>

        <div>
          <label htmlFor="insight-template" className="mb-1.5 block text-xs font-medium text-ink/65">洞察模板</label>
          <select
            id="insight-template"
            value={templateId ?? ""}
            disabled={running}
            onChange={(event) => onTemplateChange(event.target.value || null)}
            className="h-10 w-full border border-ink/15 bg-white px-3 text-sm text-ink outline-none focus:border-cinnabar focus:ring-2 focus:ring-cinnabar/15 disabled:bg-ink/5"
          >
            <option value="">通用洞察</option>
            {metricMember === "ecommerce.gmv" && <option value={GMV_TEMPLATE}>GMV 月度洞察</option>}
          </select>
        </div>

        {(["current_period", "comparison_period"] as const).map((periodKey) => (
          <fieldset key={periodKey}>
            <legend className="mb-1.5 text-xs font-medium text-ink/65">
              {periodKey === "current_period" ? "本期" : "基期"}
            </legend>
            <div className="grid grid-cols-2 gap-2">
              {(["start", "end"] as const).map((field) => (
                <label key={field} className="min-w-0">
                  <span className="sr-only">{periodKey === "current_period" ? "本期" : "基期"}{field === "start" ? "开始日期" : "结束日期"}</span>
                  <input
                    type="date"
                    required
                    disabled={running}
                    value={variables[periodKey][field]}
                    onChange={(event) => updatePeriod(periodKey, field, event.target.value)}
                    className="h-10 w-full min-w-0 border border-ink/15 bg-white px-2 text-xs text-ink outline-none focus:border-cinnabar focus:ring-2 focus:ring-cinnabar/15 disabled:bg-ink/5"
                  />
                </label>
              ))}
            </div>
          </fieldset>
        ))}

        <section aria-labelledby="insight-filters-title">
          <div className="flex items-center justify-between gap-2">
            <h3 id="insight-filters-title" className="text-xs font-medium text-ink/65">过滤条件</h3>
            <button
              type="button"
              disabled={running || dimensions.length === 0}
              onClick={() => onVariablesChange({
                ...variables,
                filters: [
                  ...variables.filters,
                  { member: dimensions[0].name, operator: "equals", values: undefined },
                ],
              })}
              title="添加过滤条件"
              aria-label="添加过滤条件"
              className="grid h-8 w-8 place-items-center rounded-md text-cinnabar transition hover:bg-cinnabar/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cinnabar/40 disabled:opacity-35"
            >
              <Plus className="h-4 w-4" aria-hidden="true" />
            </button>
          </div>
          <div className="mt-2 space-y-3">
            {variables.filters.length === 0 && <p className="text-xs text-ink/65">无额外过滤</p>}
            {variables.filters.map((filter, index) => (
              <div key={index} className="space-y-2 border-b border-ink/10 pb-3">
                <div className="flex items-center gap-2">
                  <select
                    value={filter.member}
                    disabled={running}
                    onChange={(event) => updateFilter(index, { ...filter, member: event.target.value })}
                    aria-label={`过滤条件 ${index + 1} 维度`}
                    className="h-9 min-w-0 flex-1 border border-ink/15 bg-white px-2 text-xs text-ink outline-none focus:border-cinnabar"
                  >
                    {dimensions.map((member) => <option key={member.name} value={member.name}>{member.title}</option>)}
                  </select>
                  <button
                    type="button"
                    disabled={running}
                    onClick={() => onVariablesChange({ ...variables, filters: variables.filters.filter((_, itemIndex) => itemIndex !== index) })}
                    title="删除过滤条件"
                    aria-label={`删除过滤条件 ${index + 1}`}
                    className="grid h-9 w-9 shrink-0 place-items-center rounded-md text-ink/65 transition hover:bg-oxide/10 hover:text-oxide focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-oxide/40"
                  >
                    <Trash2 className="h-4 w-4" aria-hidden="true" />
                  </button>
                </div>
                <select
                  value={filter.operator}
                  disabled={running}
                  onChange={(event) => {
                    const operator = event.target.value as InsightFilterOperator;
                    updateFilter(index, {
                      ...filter,
                      operator,
                      values: operator === "is_set" || operator === "is_not_set" ? undefined : filter.values,
                    });
                  }}
                  aria-label={`过滤条件 ${index + 1} 操作符`}
                  className="h-9 w-full border border-ink/15 bg-white px-2 text-xs text-ink outline-none focus:border-cinnabar"
                >
                  {operatorOptions.map(([operator, label]) => <option key={operator} value={operator}>{label}</option>)}
                </select>
                <FilterValuesInput filter={filter} onChange={(nextFilter) => updateFilter(index, nextFilter)} />
              </div>
            ))}
          </div>
        </section>

        <fieldset disabled={running || gmvTemplate}>
          <legend className="text-xs font-medium text-ink/65">下钻维度</legend>
          <div className="mt-2 space-y-1.5">
            {dimensions.map((member) => {
              const checked = selectedDimensions.includes(member.name);
              return (
                <label key={member.name} className="flex min-h-8 cursor-pointer items-center gap-2 px-1 text-xs text-ink/70">
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={() => onVariablesChange({
                      ...variables,
                      drill_dimensions: checked
                        ? variables.drill_dimensions.filter((item) => item !== member.name)
                        : [...variables.drill_dimensions, member.name],
                    })}
                    className="h-4 w-4 accent-cinnabar"
                  />
                  <span className="min-w-0 break-words">{member.title}</span>
                </label>
              );
            })}
            {dimensions.length === 0 && <p className="text-xs text-ink/65">暂无可用维度</p>}
          </div>
        </fieldset>
        {gmvTemplate ? (
          <p className="text-xs leading-5 text-ink/65">模板路径已锁定：地区 / 品类 / 品牌</p>
        ) : variables.drill_dimensions.length === 0 ? (
          <p className="text-xs leading-5 text-ink/65">未选维度时仅生成概览、趋势与智能总结。</p>
        ) : null}
      </div>

      <div className="border-t border-ink/10 px-5 py-4">
        {validationError && <p role="alert" className="mb-3 text-xs leading-5 text-oxide">{validationError}</p>}
        {running ? (
          <button
            type="button"
            onClick={(event) => {
              event.preventDefault();
              onStop();
            }}
            className="flex h-11 w-full items-center justify-center gap-2 rounded-md border border-oxide/30 bg-white text-sm font-semibold text-oxide transition hover:bg-oxide/5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-oxide/40"
          >
            <Square className="h-4 w-4" aria-hidden="true" />停止生成
          </button>
        ) : (
          <button
            type="submit"
            disabled={catalogLoading || measures.length === 0}
            className="flex h-11 w-full items-center justify-center gap-2 rounded-md bg-cinnabar text-sm font-semibold text-white transition hover:bg-[#0B6178] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cinnabar/50 focus-visible:ring-offset-2 disabled:cursor-not-allowed disabled:bg-cinnabar/40"
          >
            <Play className="h-4 w-4" aria-hidden="true" />生成报告
          </button>
        )}
      </div>
    </form>
  );
}
