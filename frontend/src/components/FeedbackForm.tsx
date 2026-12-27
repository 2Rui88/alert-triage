import { useRef, useState, type FormEvent } from 'react';
import { isApiError } from '../api/http';
import type {
  FeedbackJudgement,
  FeedbackPayload,
  FeedbackResponse,
} from '../api/types';
import { Alert, ErrorAlert } from './Alert';
import { Icon } from './Icon';
import { Spinner } from './Spinner';

export const MAX_COMMENT_LENGTH = 1000;

interface JudgementOption {
  value: FeedbackJudgement;
  label: string;
}

const CONCLUSION_OPTIONS: ReadonlyArray<JudgementOption> = [
  { value: 'yes', label: '正确' },
  { value: 'no', label: '不正确' },
  { value: 'unsure', label: '不确定' },
];

const EVIDENCE_OPTIONS: ReadonlyArray<JudgementOption> = [
  { value: 'yes', label: '有帮助' },
  { value: 'no', label: '没有帮助' },
  { value: 'unsure', label: '不确定' },
];

export interface FeedbackFormProps {
  reportId: string;
  onSubmit: (payload: FeedbackPayload) => Promise<FeedbackResponse>;
}

interface FieldErrors {
  conclusion?: string;
  evidence?: string;
}

function feedbackErrorCopy(error: unknown): string | undefined {
  if (isApiError(error) && error.status === 403) {
    return '你没有提交反馈的权限（需要 incidents:feedback）。如需反馈，请联系管理员或切换账号。';
  }
  return undefined;
}

/**
 * 对当前报告提交反馈：结论正确性、证据有用性与可选评论。
 * 反馈只记录用于后续复盘，不直接修改报告，也不会触发任何动作。
 */
export function FeedbackForm({ reportId, onSubmit }: FeedbackFormProps) {
  const [conclusion, setConclusion] = useState<FeedbackJudgement | ''>('');
  const [evidence, setEvidence] = useState<FeedbackJudgement | ''>('');
  const [comment, setComment] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [success, setSuccess] = useState<FeedbackResponse | null>(null);
  const conclusionRef = useRef<HTMLFieldSetElement>(null);
  const evidenceRef = useRef<HTMLFieldSetElement>(null);

  const clearTransient = () => {
    if (error) setError(null);
    if (success) setSuccess(null);
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submitting) return;

    const nextErrors: FieldErrors = {};
    if (!conclusion) nextErrors.conclusion = '请选择结论是否正确。';
    if (!evidence) nextErrors.evidence = '请选择证据是否有帮助。';
    if (nextErrors.conclusion || nextErrors.evidence) {
      setFieldErrors(nextErrors);
      setError(null);
      setSuccess(null);
      if (nextErrors.conclusion) {
        conclusionRef.current?.querySelector<HTMLInputElement>('input')?.focus();
      } else {
        evidenceRef.current?.querySelector<HTMLInputElement>('input')?.focus();
      }
      return;
    }

    setFieldErrors({});
    setSubmitting(true);
    setError(null);
    setSuccess(null);
    try {
      const trimmedComment = comment.trim();
      const payload: FeedbackPayload = {
        report_id: reportId,
        conclusion_correct: conclusion as FeedbackJudgement,
        evidence_useful: evidence as FeedbackJudgement,
        ...(trimmedComment !== '' ? { comment: trimmedComment } : {}),
      };
      const response = await onSubmit(payload);
      setSuccess(response);
      setConclusion('');
      setEvidence('');
      setComment('');
    } catch (submitError) {
      setError(submitError);
    } finally {
      setSubmitting(false);
    }
  };

  const errorCopy = feedbackErrorCopy(error);

  return (
    <section className="card feedback-card" aria-labelledby="feedback-heading">
      <header className="card__head">
        <div>
          <p className="eyebrow">FEEDBACK</p>
          <h2 id="feedback-heading" className="card__title">
            <Icon name="message-square" size={17} />
            报告反馈
          </h2>
        </div>
        <span className="pill pill--readonly">
          <Icon name="shield" size={13} />
          仅记录反馈
        </span>
      </header>

      <p className="feedback-desc">
        你的判断会记录到本事件中，用于后续复盘与改进调查质量。反馈不会直接修改当前报告，也不会触发任何变更或审批。
      </p>

      {success ? (
        <Alert tone="success" title="反馈已提交">
          <p>
            感谢你的补充。反馈已记录
            {success.id ? (
              <>
                （编号：<code className="mono break-all">{success.id}</code>）
              </>
            ) : null}
            ，不会修改当前报告。
          </p>
        </Alert>
      ) : null}

      {error ? (
        <ErrorAlert
          error={error}
          title="反馈提交失败"
          message={errorCopy ?? (error instanceof Error && !isApiError(error) ? error.message : undefined)}
        />
      ) : null}

      <form className="feedback-form" onSubmit={(event) => void handleSubmit(event)} noValidate>
        <div className="feedback-grid">
          <fieldset
            ref={conclusionRef}
            className="choice-fieldset"
            aria-describedby={fieldErrors.conclusion ? 'feedback-conclusion-error' : undefined}
          >
            <legend className="field__label">
              结论是否正确？
              <span className="required-mark" aria-hidden="true">
                {' '}
                *
              </span>
              <span className="sr-only">（必选）</span>
            </legend>
            <div className="choice-row">
              {CONCLUSION_OPTIONS.map((option) => (
                <label
                  key={option.value}
                  className={`choice ${conclusion === option.value ? 'choice--checked' : ''}`}
                >
                  <input
                    type="radio"
                    name="conclusion_correct"
                    value={option.value}
                    checked={conclusion === option.value}
                    onChange={() => {
                      setConclusion(option.value);
                      setFieldErrors((prev) => ({ ...prev, conclusion: undefined }));
                      clearTransient();
                    }}
                    disabled={submitting}
                  />
                  <span>{option.label}</span>
                </label>
              ))}
            </div>
            {fieldErrors.conclusion ? (
              <p id="feedback-conclusion-error" className="field__error" role="alert">
                {fieldErrors.conclusion}
              </p>
            ) : null}
          </fieldset>

          <fieldset
            ref={evidenceRef}
            className="choice-fieldset"
            aria-describedby={fieldErrors.evidence ? 'feedback-evidence-error' : undefined}
          >
            <legend className="field__label">
              证据是否有帮助？
              <span className="required-mark" aria-hidden="true">
                {' '}
                *
              </span>
              <span className="sr-only">（必选）</span>
            </legend>
            <div className="choice-row">
              {EVIDENCE_OPTIONS.map((option) => (
                <label
                  key={option.value}
                  className={`choice ${evidence === option.value ? 'choice--checked' : ''}`}
                >
                  <input
                    type="radio"
                    name="evidence_useful"
                    value={option.value}
                    checked={evidence === option.value}
                    onChange={() => {
                      setEvidence(option.value);
                      setFieldErrors((prev) => ({ ...prev, evidence: undefined }));
                      clearTransient();
                    }}
                    disabled={submitting}
                  />
                  <span>{option.label}</span>
                </label>
              ))}
            </div>
            {fieldErrors.evidence ? (
              <p id="feedback-evidence-error" className="field__error" role="alert">
                {fieldErrors.evidence}
              </p>
            ) : null}
          </fieldset>
        </div>

        <div className="field">
          <div className="field__label-row">
            <label htmlFor="feedback-comment" className="field__label">
              补充说明（可选）
            </label>
            <span className="field__counter">{comment.length}/{MAX_COMMENT_LENGTH}</span>
          </div>
          <textarea
            id="feedback-comment"
            name="comment"
            className="textarea"
            rows={3}
            value={comment}
            maxLength={MAX_COMMENT_LENGTH}
            placeholder="例如：结论方向正确，但希望补充数据库连接池的证据；或说明实际根因与报告不同的地方。"
            onChange={(event) => {
              setComment(event.target.value);
              clearTransient();
            }}
            disabled={submitting}
            aria-describedby="feedback-comment-help"
          />
          <p id="feedback-comment-help" className="field__help">
            请勿在反馈中填写密码、Token、密钥或完整敏感日志。
          </p>
        </div>

        <div className="feedback-form__actions">
          <p className="feedback-form__hint">
            <Icon name="shield" size={14} />
            反馈只追加记录；不会直接修改报告、生成经验或执行任何操作。
          </p>
          <button type="submit" className="btn btn--primary" disabled={submitting}>
            {submitting ? <Spinner size="sm" /> : <Icon name="send" size={15} />}
            {submitting ? '提交中…' : '提交反馈'}
          </button>
        </div>
      </form>
    </section>
  );
}
