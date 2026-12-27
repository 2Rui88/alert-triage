import { useState, type ReactNode } from 'react';
import { Navigate, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { isApiError } from '../api/http';
import { useAuth } from '../auth/AuthContext';
import { Alert, ErrorAlert } from '../components/Alert';
import { Brand, BrandMark } from '../components/Brand';
import { Icon, type IconName } from '../components/Icon';
import { Spinner } from '../components/Spinner';
import { StatePanel } from '../components/StateViews';
import { describeError, errorTrace } from '../lib/errors';
import { getInitials } from '../lib/format';
import { roleLabel } from '../lib/labels';
import { safeNextPath } from '../lib/safeNext';
import { useDocumentTitle } from '../hooks/useDocumentTitle';
import type { DevUser } from '../api/types';

interface Notice {
  tone: 'warning' | 'info' | 'success';
  text: string;
}

function resolveNotice(authNotice: string | null, stateReason: unknown): Notice | null {
  const reason = typeof stateReason === 'string' ? stateReason : null;
  if (authNotice === 'session_expired' || reason === 'session_expired') {
    return { tone: 'warning', text: '登录状态已失效或会话已过期，请重新登录后继续。' };
  }
  // 主动退出优先于 RequireAuth 兜底重定向可能附带的 auth_required（两者可能竞态）。
  if (authNotice === 'logged_out' || reason === 'logged_out') {
    return { tone: 'success', text: '你已安全退出登录。' };
  }
  if (reason === 'auth_required') {
    return { tone: 'info', text: '请先登录后再访问该页面。' };
  }
  return null;
}

const HERO_FEATURES: ReadonlyArray<{ icon: IconName; title: string; text: string }> = [
  {
    icon: 'activity',
    title: '规则优先的分诊',
    text: '按请求类型、复杂度与风险下限确定只读调查范围；低置信不越权，写意图只做分析。',
  },
  {
    icon: 'file-text',
    title: '可追溯的证据与报告',
    text: '每条结论绑定本轮只读证据；证据可逐条打开核对来源、观察时间与内容哈希。',
  },
  {
    icon: 'shield',
    title: '只读、不执行',
    text: '仅提供诊断结论与人工建议，不包含修复执行、审批或任何生产写操作入口。',
  },
];

function LoginLayout({ children }: { children: ReactNode }) {
  return (
    <div className="login-page">
      <aside className="login-hero" aria-label="产品简介">
        <div className="login-hero__inner">
          <Brand />
          <div className="login-hero__content">
            <p className="eyebrow eyebrow--on-dark">READ-ONLY INCIDENT INTELLIGENCE</p>
            <h1 className="login-hero__title">
              让每一次线上告警，
              <br />
              都有据可查。
            </h1>
            <p className="login-hero__lead">
              面向值班与响应团队的只读排障工作台。从告警分诊、有界调查到可验证报告，每一步都绑定本轮证据，结论按证据强度分级呈现。
            </p>
            <ul className="login-features">
              {HERO_FEATURES.map((feature) => (
                <li key={feature.title} className="login-feature">
                  <span className="login-feature__icon" aria-hidden="true">
                    <Icon name={feature.icon} size={19} />
                  </span>
                  <div>
                    <p className="login-feature__title">{feature.title}</p>
                    <p className="login-feature__text">{feature.text}</p>
                  </div>
                </li>
              ))}
            </ul>
          </div>
          <p className="login-hero__foot">
            <Icon name="shield" size={15} />
            阶段 1 · 只读排障闭环 · 仅用于诊断与人工决策参考，不执行任何变更
          </p>
        </div>
      </aside>

      <main id="main-content" className="login-main" tabIndex={-1}>
        <div className="login-panel">{children}</div>
        <p className="login-page__legal">
          <Icon name="lock" size={13} />
          会话由 HttpOnly Cookie 维持，页面不保存密码或访问令牌。不展示或宣称任何评测成绩。
        </p>
      </main>
    </div>
  );
}

function isUsableDevUser(value: unknown): value is DevUser {
  return (
    typeof value === 'object' &&
    value !== null &&
    typeof (value as { id?: unknown }).id === 'string' &&
    (value as { id: string }).id !== ''
  );
}

/** 登录页：OIDC 单点登录（整页跳转）或开发环境用户选择；?next= 仅接受站内事件/通知路径。 */
export function LoginPage() {
  useDocumentTitle('登录');
  const { status, config, error, authNotice, loginWithDevUser, loginWithOidc, retry } = useAuth();
  const [searchParams] = useSearchParams();
  const location = useLocation();
  const navigate = useNavigate();
  const [devPending, setDevPending] = useState<string | null>(null);
  const [devError, setDevError] = useState<unknown>(null);

  const target = safeNextPath(searchParams.get('next'));
  const stateReason = (location.state as { reason?: unknown } | null)?.reason;
  const notice = resolveNotice(authNotice, stateReason);

  if (status === 'loading') {
    return (
      <div className="fullpage" role="status" aria-live="polite">
        <div className="fullpage__card fullpage__card--quiet">
          <Brand />
          <div className="fullpage__loader">
            <Spinner size="lg" />
            <span>正在检查登录状态…</span>
          </div>
        </div>
      </div>
    );
  }

  if (status === 'authenticated') {
    return <Navigate to={target} replace />;
  }

  if (status === 'error') {
    const desc = describeError(error);
    const trace = errorTrace(error);
    return (
      <LoginLayout>
        <Brand compact className="login-panel__brand" />
        <div className="login-error" role="alert">
          <StatePanel
            tone="error"
            icon="wifi-off"
            title="登录暂不可用"
            headingAs="h1"
            description={
              <p>
                没有成功连接到认证服务，因此暂时无法判断登录状态或加载登录方式。请稍后重试；如持续失败，请联系值班管理员。
              </p>
            }
            details={
              <p className="state-meta">
                {desc.message}
                {trace ? ` · ${trace}` : ''}
              </p>
            }
            actions={
              <button type="button" className="btn btn--primary" onClick={retry}>
                <Icon name="refresh" size={15} />
                重试
              </button>
            }
          />
        </div>
      </LoginLayout>
    );
  }

  const mode = typeof config?.mode === 'string' ? config.mode : '';
  // `oidc_enabled === false` 是显式关闭信号，优先于 mode 名称的兼容推断。
  const oidcEnabled =
    config?.oidc_enabled !== false &&
    (config?.oidc_enabled === true || mode.toLowerCase().includes('oidc') || mode === 'sso');
  const devUsers = Array.isArray(config?.dev_users)
    ? config.dev_users.filter(isUsableDevUser)
    : [];
  const hasMethod = oidcEnabled || devUsers.length > 0;

  const modeLabel = oidcEnabled
    ? '企业单点登录'
    : mode === 'dev' || devUsers.length > 0
      ? '开发环境登录'
      : '';

  const handleDevLogin = async (userId: string) => {
    if (devPending !== null) return;
    setDevPending(userId);
    setDevError(null);
    try {
      await loginWithDevUser(userId);
      navigate(target, { replace: true });
    } catch (loginError) {
      setDevError(loginError);
    } finally {
      setDevPending(null);
    }
  };

  return (
    <LoginLayout>
      <div className="login-card">
        <Brand compact className="login-panel__brand" />

        <div className="login-card__head">
          <div>
            <p className="eyebrow">SIGN IN</p>
            <h1 className="login-title">登录工作台</h1>
            <p className="login-subtitle">使用你的工作身份进入事件中心，查看并调查与你相关的告警。</p>
          </div>
          {modeLabel ? <span className="pill pill--neutral login-mode">{modeLabel}</span> : null}
        </div>

        {notice ? (
          <Alert tone={notice.tone} className="login-notice">
            <p>{notice.text}</p>
          </Alert>
        ) : null}

        {!hasMethod ? (
          <Alert
            tone="warning"
            title="暂无可用的登录方式"
            action={
              <button type="button" className="btn btn--secondary btn--sm" onClick={retry}>
                重新检查
              </button>
            }
          >
            <p>
              当前服务未启用企业单点登录，也没有下发开发账号。请确认服务端认证配置（OIDC 或非生产环境的 dev 登录）后重试。
            </p>
          </Alert>
        ) : null}

        {oidcEnabled ? (
          <section className="login-method" aria-labelledby="login-oidc-heading">
            <h2 id="login-oidc-heading" className="sr-only">
              企业单点登录
            </h2>
            <button
              type="button"
              className="btn btn--primary btn--lg btn--block login-oidc-btn"
              onClick={() => loginWithOidc(target)}
            >
              <Icon name="shield" size={18} />
              使用企业账号登录（SSO）
              <Icon name="arrow-right" size={17} className="login-oidc-btn__arrow" />
            </button>
            <p className="login-method__hint">
              将跳转到企业统一身份认证，完成登录后返回工作台。登录状态由服务端会话与 HttpOnly Cookie 维持。
            </p>
          </section>
        ) : null}

        {oidcEnabled && devUsers.length > 0 ? (
          <div className="login-divider" role="separator" aria-label="或使用开发账号">
            <span>或使用开发账号登录</span>
          </div>
        ) : null}

        {devUsers.length > 0 ? (
          <section className="login-method" aria-labelledby="login-dev-heading">
            <div className="login-method__head">
              <h2 id="login-dev-heading" className="login-method__title">
                {oidcEnabled ? '开发环境账号' : '选择开发账号登录'}
              </h2>
              <span className="pill pill--warning">仅限非生产环境</span>
            </div>
            <p className="login-method__hint">
              开发登录由服务端显式开启，仅用于本地与测试环境；生产环境禁用。请选择一个账号直接进入工作台。
            </p>

            {devError ? (
              <ErrorAlert
                error={devError}
                title="登录失败"
                message={
                  isApiError(devError) && devError.status === 403
                    ? '当前环境不允许使用开发账号登录。'
                    : undefined
                }
              />
            ) : null}

            <ul className="dev-users" aria-label="开发环境用户">
              {devUsers.map((devUser) => {
                const displayName = devUser.display_name?.trim() || devUser.id;
                const roles = Array.isArray(devUser.roles) ? devUser.roles : [];
                const roleText = roles.length > 0 ? roles.map(roleLabel).join(' · ') : '未分配角色';
                const pending = devPending === devUser.id;
                return (
                  <li key={devUser.id}>
                    <button
                      type="button"
                      className="dev-user"
                      onClick={() => {
                        void handleDevLogin(devUser.id);
                      }}
                      disabled={devPending !== null}
                      aria-label={`以 ${displayName}（${roleText}）身份登录`}
                    >
                      <span className="avatar avatar--md" aria-hidden="true">
                        {getInitials(displayName)}
                      </span>
                      <span className="dev-user__text">
                        <span className="dev-user__name">{displayName}</span>
                        <span className="dev-user__roles">
                          {roleText}
                          <span className="dev-user__id mono">{devUser.id}</span>
                        </span>
                      </span>
                      {pending ? (
                        <Spinner size="md" />
                      ) : (
                        <Icon name="arrow-right" size={18} className="dev-user__arrow" />
                      )}
                    </button>
                  </li>
                );
              })}
            </ul>
          </section>
        ) : null}

        <p className="login-card__foot">
          <Icon name="shield" size={14} />
          本工作台仅用于只读排障与人工决策参考，不提供执行修复或审批入口。
        </p>
      </div>
      <div className="login-panel__mark" aria-hidden="true">
        <BrandMark size={150} />
      </div>
      <span className="sr-only" role="status" aria-live="polite">
        {devPending ? '正在登录，请稍候…' : ''}
      </span>
    </LoginLayout>
  );
}
