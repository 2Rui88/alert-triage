import { safeNextPath } from './safeNext';

export const OIDC_LOGIN_ENDPOINT = '/api/v1/auth/oidc/login';

/** 构造 OIDC 登录入口 URL；`next` 必须是白名单内的站内路径。 */
export function buildOidcLoginUrl(next: string | null | undefined): string {
  return `${OIDC_LOGIN_ENDPOINT}?next=${encodeURIComponent(safeNextPath(next))}`;
}

/** 独立封装以便测试替身；生产环境走整页跳转到 IdP。 */
export function assignLocation(url: string): void {
  window.location.assign(url);
}

export function startOidcLogin(next: string | null | undefined): void {
  assignLocation(buildOidcLoginUrl(next));
}
