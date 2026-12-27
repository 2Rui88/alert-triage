import { useRef, useState, type FormEvent } from 'react';
import { isApiError } from '../api/http';
import type { AskQuestionResponse } from '../api/types';
import { createIdempotencyKey } from '../lib/ids';
import { Alert, ErrorAlert } from './Alert';
import { Icon } from './Icon';
import { Spinner } from './Spinner';

export const MAX_QUESTION_LENGTH = 2000;

export interface AskFormProps {
  onSubmit: (question: string, idempotencyKey: string) => Promise<AskQuestionResponse>;
  /** 202 接受后回调（页面据此开始轮询新运行）。 */
  onAccepted?: (response: AskQuestionResponse, question: string) => void;
}

function askErrorCopy(error: unknown): string | undefined {
  if (!isApiError(error)) return undefined;
  if (error.status === 403) return '你没有发起追问的权限（需要 incidents:ask）。如需追问，请联系管理员或切换账号。';
  if (error.status === 429) return '提问过于频繁，请稍后再试。';
  if (error.status === 409) return '当前状态暂时不允许追问（可能有调查正在进行），请稍后刷新页面再试。';
  return undefined;
}

/**
 * 追问表单：提交 `{question}`，并为每次逻辑提交生成/复用 Idempotency-Key。
 * 失败后重试同一问题会复用同一 key（避免重复创建调查）；修改问题后生成新 key。
 * 仅创建只读调查，不包含任何执行/审批操作。
 */
export function AskForm({ onSubmit, onAccepted }: AskFormProps) {
  const [text, setText] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [validationError, setValidationError] = useState<string | null>(null);
  const [success, setSuccess] = useState<{ response: AskQuestionResponse; question: string } | null>(
    null,
  );
  const pendingRef = useRef<{ question: string; key: string } | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  const trimmed = text.trim();
  const remaining = MAX_QUESTION_LENGTH - text.length;

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submitting) return;
    if (trimmed === '') {
      setValidationError('请输入追问内容后再提交。');
      setError(null);
      setSuccess(null);
      textareaRef.current?.focus();
      return;
    }
    setValidationError(null);

    let pending = pendingRef.current;
    if (!pending || pending.question !== trimmed) {
      pending = { question: trimmed, key: createIdempotencyKey() };
      pendingRef.current = pending;
    }

    setSubmitting(true);
    setError(null);
    setSuccess(null);
    try {
      const response = await onSubmit(trimmed, pending.key);
      pendingRef.current = null;
      setText('');
      setSuccess({ response, question: trimmed });
      onAccepted?.(response, trimmed);
    } catch (submitError) {
      // 4xx 校验类失败没有创建运行，下次提交用新 key；网络/5xx/409/429 保留 key 以安全重试。
      if (
        isApiError(submitError) &&
        submitError.status >= 400 &&
        submitError.status < 500 &&
        submitError.status !== 408 &&
        submitError.status !== 409 &&
        submitError.status !== 429
      ) {
        pendingRef.current = null;
      }
      setError(submitError);
    } finally {
      setSubmitting(false);
    }
  };

  const errorCopy = askErrorCopy(error);

  return (
    <section className="card ask-card" aria-labelledby="ask-heading">
      <header className="card__head">
        <div>
          <p className="eyebrow">FOLLOW-UP</p>
          <h2 id="ask-heading" className="card__title">
            <Icon name="message-square" size={18} />
            继续追问
          </h2>
        </div>
        <span className="pill pill--readonly">
          <Icon name="shield" size={13} />
          只读调查
        </span>
      </header>

      <p className="ask-desc">
        围绕本事件补充线索、询问根因或下一步排查方向。提交后会开启一轮新的只读调查，智能体会在既定预算内使用只读工具并校验证据；不会执行任何命令或变更。
      </p>

      {success ? (
        <Alert tone="success" title={success.response.duplicate ? '该追问此前已提交' : '追问已提交'}>
          {success.response.duplicate ? (
            <p>服务端已识别到重复提交，已返回同一轮调查，不会重复创建运行。</p>
          ) : (
            <p>新调查已进入队列，页面会自动刷新调查进度。</p>
          )}
          {success.response.run_id ? (
            <p>
              运行 ID：<code className="mono break-all">{success.response.run_id}</code>
              {success.response.status ? ` · 状态：${success.response.status}` : ''}
            </p>
          ) : null}
        </Alert>
      ) : null}

      {error ? (
        <ErrorAlert
          error={error}
          title="追问提交失败"
          message={errorCopy ?? (error instanceof Error && !isApiError(error) ? error.message : undefined)}
        />
      ) : null}

      <form className="ask-form" onSubmit={(event) => void handleSubmit(event)} noValidate>
        <div className="field">
          <div className="field__label-row">
            <label htmlFor="ask-question" className="field__label">
              追问内容
            </label>
            <span className={`field__counter ${remaining < 100 ? 'field__counter--warn' : ''}`}>
              还可输入 {remaining} 字
            </span>
          </div>
          <textarea
            ref={textareaRef}
            id="ask-question"
            name="question"
            className="textarea"
            rows={4}
            value={text}
            maxLength={MAX_QUESTION_LENGTH}
            placeholder="例如：请核对 14:20–14:35 之间 payment-service 的数据库连接池与慢查询，确认是否与本次超时告警相关。"
            onChange={(event) => {
              setText(event.target.value);
              if (error) setError(null);
              if (success) setSuccess(null);
              if (validationError) setValidationError(null);
            }}
            disabled={submitting}
            aria-describedby={validationError ? 'ask-help ask-error' : 'ask-help'}
            aria-invalid={validationError ? true : undefined}
            aria-required="true"
          />
          {validationError ? (
            <p id="ask-error" className="field__error" role="alert">
              {validationError}
            </p>
          ) : null}
          <p id="ask-help" className="field__help">
            请描述现象、时间范围或已排查过的方向，有助于缩小只读调查范围。请勿输入密码、Token、密钥等敏感信息。
          </p>
        </div>
        <div className="ask-form__actions">
          <p className="ask-form__hint">
            <Icon name="shield" size={14} />
            仅创建只读调查；相同内容重试不会重复创建运行。
          </p>
          <button type="submit" className="btn btn--primary" disabled={submitting}>
            {submitting ? <Spinner size="sm" /> : <Icon name="send" size={15} />}
            {submitting ? '提交中…' : '提交追问'}
          </button>
        </div>
      </form>
    </section>
  );
}
