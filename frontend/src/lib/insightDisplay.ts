export function formatInsightNumber(value: unknown) {
  if (value === null || value === undefined || value === "") return "—";
  const numeric = Number(value);
  if (!Number.isFinite(numeric)) return String(value);
  return new Intl.NumberFormat("zh-CN", {
    maximumFractionDigits: 4,
  }).format(numeric);
}

export function formatInsightPercent(value: unknown) {
  if (value === null || value === undefined || value === "") return "—";
  const numeric = Number(value);
  if (!Number.isFinite(numeric)) return "—";
  return `${(numeric * 100).toFixed(2)}%`;
}

export function trendBarWidth(value: unknown, maximum: number) {
  const numeric = Math.abs(Number(value));
  if (!Number.isFinite(numeric) || maximum <= 0) return 0;
  return Math.min(100, (numeric / maximum) * 100);
}
