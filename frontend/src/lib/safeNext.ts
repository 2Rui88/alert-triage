/**
 * 登录后跳转目标的白名单校验，防止开放重定向。
 *
 * 只接受站内 `/incidents...` 与 `/notifications...` 路径；其余一律回退到 /incidents。
 * 拒绝协议相对地址（//evil）、反斜杠、控制字符、双重编码绕过与非白名单路径。
 */

export const DEFAULT_NEXT_PATH = '/incidents';

/**
 * 检测控制字符（0x00–0x1f、0x7f）与反斜杠。
 * 这里用逐字符判断而不是正则，避免 `no-control-regex` 规则与可读性问题。
 */
function hasUnsafeCharacters(value: string): boolean {
  for (let index = 0; index < value.length; index += 1) {
    const code = value.charCodeAt(index);
    if (code <= 0x1f || code === 0x7f || code === 0x5c) return true;
  }
  return false;
}

function isAllowedPathname(pathname: string): boolean {
  return (
    pathname === '/incidents' ||
    pathname.startsWith('/incidents/') ||
    pathname === '/notifications' ||
    pathname.startsWith('/notifications/')
  );
}

export function safeNextPath(raw: string | null | undefined): string {
  if (typeof raw !== 'string') return DEFAULT_NEXT_PATH;
  const value = raw.trim();
  if (value === '' || !value.startsWith('/')) return DEFAULT_NEXT_PATH;
  if (value.startsWith('//') || value.startsWith('/\\')) return DEFAULT_NEXT_PATH;
  // 反斜杠会被部分浏览器当作路径分隔符；控制字符可用于头部/URL 混淆。
  if (hasUnsafeCharacters(value)) return DEFAULT_NEXT_PATH;

  let decoded: string;
  try {
    decoded = decodeURIComponent(value);
  } catch {
    return DEFAULT_NEXT_PATH;
  }
  if (hasUnsafeCharacters(decoded) || decoded.startsWith('//')) {
    return DEFAULT_NEXT_PATH;
  }

  try {
    const base = 'http://frontend.invalid';
    const url = new URL(value, base);
    if (url.origin !== base || !isAllowedPathname(url.pathname)) {
      return DEFAULT_NEXT_PATH;
    }
    if (decoded !== value) {
      // 防止 `/%2F%2Fevil.com`、`/incidents/%2e%2e/login` 一类编码绕过。
      const decodedUrl = new URL(decoded, base);
      if (decodedUrl.origin !== base || !isAllowedPathname(decodedUrl.pathname)) {
        return DEFAULT_NEXT_PATH;
      }
    }
    return `${url.pathname}${url.search}${url.hash}`;
  } catch {
    return DEFAULT_NEXT_PATH;
  }
}

/** 提取当前站内路径作为登录后的 next 目标（本身也会经过白名单校验）。 */
export function nextFromLocation(location: {
  pathname: string;
  search?: string;
  hash?: string;
}): string {
  return safeNextPath(`${location.pathname}${location.search ?? ''}${location.hash ?? ''}`);
}
