import { describe, expect, it } from 'vitest';
import { notificationTarget } from './labels';
import { buildOidcLoginUrl } from './navigation';
import { DEFAULT_NEXT_PATH, nextFromLocation, safeNextPath } from './safeNext';

describe('safeNextPath：登录后跳转白名单', () => {
  it('保留站内的 /incidents 路径及其查询串与锚点', () => {
    expect(safeNextPath('/incidents')).toBe('/incidents');
    expect(safeNextPath('/incidents/inc-001')).toBe('/incidents/inc-001');
    expect(safeNextPath('/incidents/inc-001?status=open&severity=critical')).toBe(
      '/incidents/inc-001?status=open&severity=critical',
    );
    expect(safeNextPath('/incidents/inc-001#report')).toBe('/incidents/inc-001#report');
  });

  it('允许 /notifications 与首尾空白', () => {
    expect(safeNextPath('/notifications')).toBe('/notifications');
    expect(safeNextPath('  /incidents?status=open  ')).toBe('/incidents?status=open');
  });

  it('空值、非站内路径或非白名单路径一律回退到默认事件中心', () => {
    for (const raw of [
      undefined,
      null,
      '',
      '   ',
      'incidents',
      'https://evil.example/incidents',
      'http://evil.example',
      'javascript:alert(1)',
      'data:text/html,<script>alert(1)</script>',
      '/login',
      '/login?next=/incidents',
      '/api/v1/incidents',
      '/incidents-evil',
      '/notifications-evil',
    ]) {
      expect(safeNextPath(raw)).toBe(DEFAULT_NEXT_PATH);
    }
  });

  it('拒绝协议相对地址、反斜杠与控制字符', () => {
    for (const raw of [
      '//evil.example/incidents',
      '///evil.example',
      '/\\evil.example',
      '/incidents\\..\\login',
      '/incidents\r\nLocation: https://evil.example',
      '/incidents\u0000',
      '/incidents\t',
      '/incidents%0d%0aSet-Cookie:x=1',
    ]) {
      expect(safeNextPath(raw)).toBe(DEFAULT_NEXT_PATH);
    }
  });

  it('拒绝编码绕过与路径穿越', () => {
    for (const raw of [
      '/%2F%2Fevil.example',
      '/%2f%2fevil.example/incidents',
      '/incidents/%2e%2e/login',
      '/incidents/%2E%2E/%2E%2E/login',
      '/incidents/%5cevil.example',
      '/incidents/%00',
      '/%E0%A4%A',
    ]) {
      expect(safeNextPath(raw)).toBe(DEFAULT_NEXT_PATH);
    }
  });

  it('不把站外查询参数当作跳转目标（查询串仅随站内路径保留）', () => {
    expect(safeNextPath('/incidents?next=https://evil.example')).toBe(
      '/incidents?next=https://evil.example',
    );
    expect(safeNextPath('/incidents?url=//evil.example')).toBe('/incidents?url=//evil.example');
  });
});

describe('nextFromLocation', () => {
  it('从当前地址拼出受控的 next', () => {
    expect(nextFromLocation({ pathname: '/incidents', search: '?status=open' })).toBe(
      '/incidents?status=open',
    );
    expect(
      nextFromLocation({ pathname: '/incidents/inc-001', search: '', hash: '#timeline' }),
    ).toBe('/incidents/inc-001#timeline');
  });

  it('非白名单位置回退到默认值', () => {
    expect(nextFromLocation({ pathname: '/login' })).toBe(DEFAULT_NEXT_PATH);
    expect(nextFromLocation({ pathname: '/settings' })).toBe(DEFAULT_NEXT_PATH);
  });
});

describe('buildOidcLoginUrl', () => {
  it('把合法的 next 编码进 OIDC 登录入口', () => {
    expect(buildOidcLoginUrl('/incidents/inc-001?tab=report')).toBe(
      '/api/v1/auth/oidc/login?next=%2Fincidents%2Finc-001%3Ftab%3Dreport',
    );
  });

  it('非法 next 被折叠为默认路径后再编码', () => {
    expect(buildOidcLoginUrl('//evil.example/phish')).toBe(
      '/api/v1/auth/oidc/login?next=%2Fincidents',
    );
    expect(buildOidcLoginUrl('https://evil.example')).toBe(
      '/api/v1/auth/oidc/login?next=%2Fincidents',
    );
    expect(buildOidcLoginUrl(null)).toBe('/api/v1/auth/oidc/login?next=%2Fincidents');
  });
});

describe('notificationTarget：通知跳转只接受站内事件路径', () => {
  it('接受站内 /incidents 链接', () => {
    expect(notificationTarget('/incidents/inc-001', 'inc-001')).toBe('/incidents/inc-001');
    expect(notificationTarget('/incidents/inc-001?focus=report', null)).toBe(
      '/incidents/inc-001?focus=report',
    );
  });

  it('非事件类站内链接回退到事件详情（通知只应跳往事件）', () => {
    expect(notificationTarget('/notifications', null)).toBe('/incidents');
    expect(notificationTarget('/notifications', 'inc-001')).toBe('/incidents/inc-001');
  });

  it('空链接回退到由事件 ID 构造的站内详情路径', () => {
    expect(notificationTarget(null, 'inc-009')).toBe('/incidents/inc-009');
    expect(notificationTarget('', 'inc-009')).toBe('/incidents/inc-009');
    expect(notificationTarget(undefined, 'a/b c')).toBe('/incidents/a%2Fb%20c');
  });

  it('站外/非法链接不会成为跳转目标', () => {
    expect(notificationTarget('https://evil.example/incidents/inc-001', 'inc-001')).toBe(
      '/incidents/inc-001',
    );
    expect(notificationTarget('//evil.example/incidents', 'inc-001')).toBe('/incidents/inc-001');
    expect(notificationTarget('javascript:alert(1)', 'inc-001')).toBe('/incidents/inc-001');
    expect(notificationTarget('/login', 'inc-001')).toBe('/incidents/inc-001');
    expect(notificationTarget('/incidents/../../admin', 'inc-001')).toBe('/incidents/inc-001');
  });

  it('链接非法且缺少事件 ID 时回退到 /incidents', () => {
    expect(notificationTarget('https://evil.example', null)).toBe('/incidents');
    expect(notificationTarget(null, '')).toBe('/incidents');
  });
});
