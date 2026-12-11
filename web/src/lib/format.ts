const numberFormat = new Intl.NumberFormat("vi-VN");
const secondsFormat = new Intl.NumberFormat("vi-VN", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const dateFormat = new Intl.DateTimeFormat("vi-VN", { day: "2-digit", month: "2-digit", year: "numeric" });

export const formatNumber = (value: number) => numberFormat.format(value);

/** `$0.0123` (4 decimals, like the trace footer). */
export const formatUsd = (value: number) => `$${value.toFixed(4)}`;

/** Milliseconds as `1,2 s` (Vietnamese decimal comma). */
export const formatSeconds = (ms: number) => `${secondsFormat.format(ms / 1000)} s`;

export const formatDuration = (ms: number) => (ms < 1000 ? `${Math.round(ms)} ms` : formatSeconds(ms));

export const formatDate = (iso: string) => dateFormat.format(new Date(iso));

const relative = new Intl.RelativeTimeFormat("vi", { numeric: "auto" });

/** "5 phút trước", "hôm qua", … relative to `now`. */
export function formatRelative(iso: string, now: number = Date.now()): string {
  const diffSeconds = (new Date(iso).getTime() - now) / 1000;
  const abs = Math.abs(diffSeconds);
  if (abs < 45) return "vừa xong";
  if (abs < 3600) return relative.format(Math.round(diffSeconds / 60), "minute");
  if (abs < 86_400) return relative.format(Math.round(diffSeconds / 3600), "hour");
  if (abs < 7 * 86_400) return relative.format(Math.round(diffSeconds / 86_400), "day");
  return formatDate(iso);
}

/** Initials of a Vietnamese full name: first letter of the family name and of the given name. */
export function initials(fullName: string): string {
  const parts = fullName.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "?";
  if (parts.length === 1) return parts[0][0].toUpperCase();
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}
