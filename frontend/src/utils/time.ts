function parseBackendDate(value: string) {
  const normalized = value.trim();
  if (!normalized) return null;
  const hasTimezone = /(?:Z|[+-]\d{2}:\d{2})$/i.test(normalized);
  const iso = hasTimezone ? normalized : `${normalized}Z`;
  const timestamp = Date.parse(iso);
  if (Number.isNaN(timestamp)) return null;
  return new Date(timestamp);
}

export function formatRelativeTime(value: string, now = new Date()) {
  const date = parseBackendDate(value);
  if (!date) return "";
  const diff = Math.max(0, now.getTime() - date.getTime());
  const minutes = Math.max(1, Math.floor(diff / 60000));
  if (minutes < 60) return `${minutes} 分钟`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} 小时`;
  return `${Math.floor(hours / 24)} 天`;
}

export function formatClockTime(value: string) {
  const date = parseBackendDate(value);
  if (!date) return "";
  return new Intl.DateTimeFormat("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(date);
}

export function formatDateTime(value: string) {
  const date = parseBackendDate(value);
  if (!date) return "";
  return new Intl.DateTimeFormat("zh-CN", {
    year: "numeric",
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(date);
}
