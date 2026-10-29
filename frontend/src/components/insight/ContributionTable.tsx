import { formatInsightNumber, formatInsightPercent } from "../../lib/insightDisplay";

type ContributionRow = {
  member?: unknown;
  current?: unknown;
  baseline?: unknown;
  change?: unknown;
  structure_share?: unknown;
  net_change_share?: unknown;
  status?: unknown;
};

export function ContributionTable({
  data,
  mode = "change_contribution",
}: {
  data: Record<string, unknown>;
  mode?: "structure_contribution" | "change_contribution";
}) {
  const rows = Array.isArray(data.rows) ? (data.rows as ContributionRow[]) : [];
  const shareField = mode === "structure_contribution" ? "structure_share" : "net_change_share";

  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[760px] text-sm">
        <caption className="sr-only">
          {mode === "structure_contribution" ? "结构贡献分解" : "变化贡献分解"}
        </caption>
        <thead>
          <tr className="border-y border-ink/10 bg-paper text-left text-xs text-ink/65">
            <th scope="col" className="px-4 py-2.5 font-medium">维度成员</th>
            <th scope="col" className="px-4 py-2.5 text-right font-medium">本期</th>
            <th scope="col" className="px-4 py-2.5 text-right font-medium">基期</th>
            <th scope="col" className="px-4 py-2.5 text-right font-medium">变化额</th>
            <th scope="col" className="px-4 py-2.5 text-right font-medium">
              {mode === "structure_contribution" ? "结构占比" : "变化贡献率"}
            </th>
            <th scope="col" className="w-20 px-4 py-2.5 text-center font-medium">状态</th>
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 ? (
            <tr>
              <td colSpan={6} className="px-4 py-8 text-center text-ink/65">暂无贡献数据</td>
            </tr>
          ) : (
            rows.map((row, index) => (
              <tr key={`${String(row.member)}-${index}`} className="border-b border-ink/5 last:border-0">
                <th scope="row" className="max-w-52 break-words px-4 py-3 text-left font-medium text-ink">
                  {String(row.member ?? "未映射")}
                </th>
                <td className="px-4 py-3 text-right font-mono text-xs tabular-nums">{formatInsightNumber(row.current)}</td>
                <td className="px-4 py-3 text-right font-mono text-xs tabular-nums text-ink/65">{formatInsightNumber(row.baseline)}</td>
                <td className="px-4 py-3 text-right font-mono text-xs tabular-nums">{formatInsightNumber(row.change)}</td>
                <td className="px-4 py-3 text-right font-mono text-xs tabular-nums text-cinnabar">
                  {formatInsightPercent(row[shareField])}
                </td>
                <td className="px-4 py-3 text-center text-xs text-ink/65">
                  {row.status === "missing" ? "缺失" : "有效"}
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}
