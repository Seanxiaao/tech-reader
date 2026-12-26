import type { Item } from "./api";

export function date(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  // Many posts carry a date without a time, stored as midnight UTC: read it as UTC or it slips a day.
  const text = `${d.getUTCMonth() + 1}月${d.getUTCDate()}日`;
  return d.getUTCFullYear() === new Date().getFullYear() ? text : `${d.getUTCFullYear()}年${text}`;
}

export const TIERS: Record<string, string> = { blog: "博客", paper: "论文", manual: "手动导入" };

export function details(item: Item): string {
  return [
    item.source.name,
    date(item.published_at),
    item.has_full_text ? item.minutes && `${item.minutes} 分钟` : "只有摘要",
    item.progress >= 0.05 && item.state !== "read" && `读到 ${Math.round(item.progress * 100)}%`,
  ].filter(Boolean).join(" · ");
}
