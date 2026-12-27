import type { SessionUser } from '../api/types';

export const PERMISSIONS = {
  incidentsRead: 'incidents:read',
  incidentsAsk: 'incidents:ask',
  incidentsFeedback: 'incidents:feedback',
  notificationsRead: 'notifications:read',
  notificationsMarkRead: 'notifications:mark_read',
} as const;

/**
 * 仅用于界面显隐（不是安全边界；服务端仍会逐次鉴权）。
 * 权限缺失时返回 false，操作按钮不渲染。
 */
export function hasPermission(
  user: SessionUser | null | undefined,
  permission: string,
): boolean {
  if (!user || !Array.isArray(user.permissions)) return false;
  return user.permissions.includes(permission);
}

export function hasAnyPermission(
  user: SessionUser | null | undefined,
  permissions: ReadonlyArray<string>,
): boolean {
  return permissions.some((permission) => hasPermission(user, permission));
}
