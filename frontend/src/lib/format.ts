/** 时间与文本展示工具：全部按浏览器本地时区展示，模型/工具内容一律当纯文本处理。 */

function pad2(value: number): string {
  return String(value).padStart(2, '0');
}

export function parseDate(value: unknown): Date | null {
  if (typeof value !== 'string' || value.trim() === '') return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

export function formatDateTime(value?: string | null): string {
  const date = parseDate(value);
  if (!date) return '—';
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
}

export function formatDateTimeFull(value?: string | null): string {
  const date = parseDate(value);
  if (!date) return '—';
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}`;
}

export function formatTime(value?: string | null): string {
  const date = parseDate(value);
  if (!date) return '—';
  return `${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}`;
}

/** 相对时间；`now` 可注入以便测试。 */
export function formatRelativeTime(value?: string | null, now: number | Date = Date.now()): string {
  const date = parseDate(value);
  if (!date) return '—';
  const nowMs = typeof now === 'number' ? now : now.getTime();
  const diff = nowMs - date.getTime();
  if (diff < -60_000) return formatDateTime(value);
  if (diff < 10_000) return '刚刚';
  if (diff < 60_000) return `${Math.floor(diff / 1000)} 秒前`;
  if (diff < 3_600_000) return `${Math.floor(diff / 60_000)} 分钟前`;
  if (diff < 86_400_000) return `${Math.floor(diff / 3_600_000)} 小时前`;
  if (diff < 7 * 86_400_000) return `${Math.floor(diff / 86_400_000)} 天前`;
  return formatDateTime(value);
}

/** 运行耗时；缺少结束时间时用 `now`（仅用于已结束的运行可传入）。 */
export function formatDuration(
  startIso?: string | null,
  endIso?: string | null,
  now: number | Date = Date.now(),
): string | null {
  const start = parseDate(startIso);
  if (!start) return null;
  const end = endIso ? parseDate(endIso) : new Date(typeof now === 'number' ? now : now.getTime());
  if (!end || end.getTime() < start.getTime()) return null;
  const ms = end.getTime() - start.getTime();
  if (ms < 1000) return '不足 1 秒';
  const totalSeconds = Math.round(ms / 1000);
  if (totalSeconds < 60) return `${totalSeconds} 秒`;
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  if (minutes < 60) return seconds > 0 ? `${minutes} 分 ${seconds} 秒` : `${minutes} 分`;
  const hours = Math.floor(minutes / 60);
  const restMinutes = minutes % 60;
  return restMinutes > 0 ? `${hours} 小时 ${restMinutes} 分` : `${hours} 小时`;
}

/** 任意值 → 单行纯文本（对象退化为 JSON 字符串），绝不当作 HTML。 */
export function looseText(value: unknown): string {
  if (value === null || value === undefined) return '';
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  if (Array.isArray(value)) {
    return value
      .map((item) => looseText(item))
      .filter((part) => part !== '')
      .join('、');
  }
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

/** 结构化值（query / metadata / 原始决策）→ 缩进纯文本。 */
export function prettyJson(value: unknown): string {
  if (value === null || value === undefined) return '';
  if (typeof value === 'string') return value;
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export function formatConfidence(value: unknown): string | null {
  if (value === null || value === undefined || value === '') return null;
  if (typeof value === 'number' && Number.isFinite(value)) {
    if (value >= 0 && value <= 1) return `${Math.round(value * 100)}%`;
    if (value > 1 && value <= 100) return `${Math.round(value)}%`;
    return String(value);
  }
  if (typeof value === 'string') {
    const trimmed = value.trim();
    if (trimmed === '') return null;
    const asNumber = Number(trimmed);
    if (Number.isFinite(asNumber)) return formatConfidence(asNumber);
    return trimmed;
  }
  return looseText(value) || null;
}

export function getInitials(displayName?: string | null): string {
  const name = (displayName ?? '').trim();
  if (name === '') return '用';
  const words = name.split(/\s+/).filter(Boolean);
  if (words.length > 1) {
    return `${Array.from(words[0] ?? '')[0] ?? ''}${Array.from(words[1] ?? '')[0] ?? ''}`.toUpperCase();
  }
  const chars = Array.from(name);
  if (/^[A-Za-z0-9]/.test(name)) {
    return chars.slice(0, 2).join('').toUpperCase();
  }
  return chars[0] ?? '用';
}

export function truncateText(value: string, maxLength: number): string {
  if (maxLength <= 1) return value.length > maxLength ? '…' : value;
  const chars = Array.from(value);
  if (chars.length <= maxLength) return value;
  return `${chars.slice(0, maxLength - 1).join('')}…`;
}

/** 用于列表“刷新于 HH:mm:ss”之类的小时间戳。 */
export function formatUpdatedAt(timestamp: number | null | undefined): string {
  if (typeof timestamp !== 'number' || !Number.isFinite(timestamp)) return '—';
  return formatTime(new Date(timestamp).toISOString());
}
