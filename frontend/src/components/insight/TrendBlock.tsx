import { formatInsightNumber, trendBarWidth } from "../../lib/insightDisplay";

type TrendPoint = {
  time?: unknown;
  value?: unknown;
};

export function TrendBlock({ data }: { data: Record<string, unknown> }) {
  const series = Array.isArray(data.series)
    ? (data.series as TrendPoint[])
    : [];
  const maximum = Math.max(
    0,
    ...series.map((point) => {
      const value = Math.abs(Number(point.value));
      return Number.isFinite(value) ? value : 0;
    }),
  );

  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[520px] table-fixed text-sm">
        <caption className="sr-only">指标时间趋势及数值</caption>
        <thead>
          <tr className="border-b border-ink/10 text-left text-xs text-ink/65">
            <th scope="col" className="w-36 px-4 py-2 font-medium">时间</th>
            <th scope="col" className="px-4 py-2 font-medium">趋势</th>
            <th scope="col" className="w-32 px-4 py-2 text-right font-medium">数值</th>
          </tr>
        </thead>
        <tbody>
          {series.length === 0 ? (
            <tr>
              <td colSpan={3} className="px-4 py-8 text-center text-ink/65">暂无趋势数据</td>
            </tr>
          ) : (
            series.map((point, index) => {
              const numeric = Number(point.value);
              const negative = Number.isFinite(numeric) && numeric < 0;
              return (
                <tr key={`${String(point.time)}-${index}`} className="border-b border-ink/5 last:border-0">
                  <th scope="row" className="px-4 py-2.5 text-left font-mono text-xs font-normal text-ink/65">
                    {String(point.time ?? "—")}
                  </th>
                  <td className="px-4 py-2.5">
                    <div className="h-2.5 w-full overflow-hidden bg-ink/5" aria-hidden="true">
                      <div
                        className={`h-full ${negative ? "bg-oxide" : "bg-cinnabar"}`}
                        style={{ width: `${trendBarWidth(point.value, maximum)}%` }}
                      />
                    </div>
                  </td>
                  <td className={`px-4 py-2.5 text-right font-mono text-xs tabular-nums ${negative ? "text-oxide" : "text-ink"}`}>
                    {formatInsightNumber(point.value)}
                  </td>
                </tr>
              );
            })
          )}
        </tbody>
      </table>
    </div>
  );
}
