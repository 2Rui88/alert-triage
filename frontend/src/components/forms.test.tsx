import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { ApiError } from '../api/http';
import type { AskQuestionResponse, FeedbackPayload, FeedbackResponse } from '../api/types';
import { AskForm, MAX_QUESTION_LENGTH } from './AskForm';
import { FeedbackForm } from './FeedbackForm';

function apiError(status: number, code: string, message: string): ApiError {
  return new ApiError({ status, code, message, requestId: 'req-form-test' });
}

describe('AskForm：追问（只读调查）', () => {
  it('空内容提交给出校验错误且不调用 API', async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    render(<AskForm onSubmit={onSubmit} />);

    await user.click(screen.getByRole('button', { name: /提交追问/ }));

    expect(await screen.findByRole('alert')).toHaveTextContent('请输入追问内容后再提交。');
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByLabelText('追问内容')).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByLabelText('追问内容')).toHaveFocus();
  });

  it('提交裁剪后的追问、生成幂等键、展示成功并回调 onAccepted', async () => {
    const user = userEvent.setup();
    const response: AskQuestionResponse = { run_id: 'run-2', status: 'queued', duplicate: false };
    const onSubmit = vi.fn(async () => response);
    const onAccepted = vi.fn();
    render(<AskForm onSubmit={onSubmit} onAccepted={onAccepted} />);

    const textarea = screen.getByLabelText('追问内容');
    await user.type(textarea, '  请核查 14:20–14:35 的连接池等待情况  ');
    await user.click(screen.getByRole('button', { name: /提交追问/ }));

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    const [question, key] = onSubmit.mock.calls[0] as unknown as [string, string];
    expect(question).toBe('请核查 14:20–14:35 的连接池等待情况');
    expect(typeof key).toBe('string');
    expect(key.length).toBeGreaterThanOrEqual(8);

    expect(await screen.findByText('追问已提交')).toBeInTheDocument();
    expect(screen.getByText(/新调查已进入队列/)).toBeInTheDocument();
    expect(screen.getByText('run-2')).toBeInTheDocument();
    expect(onAccepted).toHaveBeenCalledWith(response, '请核查 14:20–14:35 的连接池等待情况');
    expect(textarea).toHaveValue('');
  });

  it('相同内容在网络/5xx 失败后重试复用同一个 Idempotency-Key', async () => {
    const user = userEvent.setup();
    const onSubmit = vi
      .fn()
      .mockRejectedValueOnce(apiError(500, 'INTERNAL_ERROR', '服务暂时不可用'))
      .mockResolvedValueOnce({ run_id: 'run-2', status: 'queued', duplicate: false });
    render(<AskForm onSubmit={onSubmit} />);

    const textarea = screen.getByLabelText('追问内容');
    await user.type(textarea, '检查数据库连接池');
    await user.click(screen.getByRole('button', { name: /提交追问/ }));

    expect(await screen.findByText('追问提交失败')).toBeInTheDocument();
    expect(screen.getByText('服务暂时不可用')).toBeInTheDocument();
    expect(textarea).toHaveValue('检查数据库连接池');

    await user.click(screen.getByRole('button', { name: /提交追问/ }));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(2));

    const firstKey = (onSubmit.mock.calls[0] as unknown as [string, string])[1];
    const secondKey = (onSubmit.mock.calls[1] as unknown as [string, string])[1];
    expect(secondKey).toBe(firstKey);
    expect(await screen.findByText('追问已提交')).toBeInTheDocument();
  });

  it('4xx 校验失败后修改/重试会换用新的幂等键；不同问题生成不同键', async () => {
    const user = userEvent.setup();
    const onSubmit = vi
      .fn()
      .mockRejectedValueOnce(apiError(400, 'VALIDATION_FAILED', '问题内容未通过校验'))
      .mockResolvedValueOnce({ run_id: 'run-3', status: 'queued' })
      .mockResolvedValueOnce({ run_id: 'run-4', status: 'queued' });
    render(<AskForm onSubmit={onSubmit} />);

    const textarea = screen.getByLabelText('追问内容');
    await user.type(textarea, '第一个问题');
    await user.click(screen.getByRole('button', { name: /提交追问/ }));
    expect(await screen.findByText('问题内容未通过校验')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /提交追问/ }));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(2));

    await user.type(textarea, '第二个问题');
    await user.click(screen.getByRole('button', { name: /提交追问/ }));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(3));

    const keys = (onSubmit.mock.calls as unknown as Array<[string, string]>).map((call) => call[1]);
    expect(new Set(keys).size).toBe(3);
    expect((onSubmit.mock.calls[2] as unknown as [string])[0]).toBe('第二个问题');
  });

  it('409/429/403 给出可操作的中文提示', async () => {
    const user = userEvent.setup();
    const onSubmit = vi
      .fn()
      .mockRejectedValueOnce(apiError(409, 'INVALID_STATE', '已有调查正在进行'))
      .mockRejectedValueOnce(apiError(429, 'RATE_LIMITED', '过于频繁'))
      .mockRejectedValueOnce(apiError(403, 'FORBIDDEN', '缺少权限'));
    render(<AskForm onSubmit={onSubmit} />);

    const textarea = screen.getByLabelText('追问内容');
    await user.type(textarea, '请排查原因');
    await user.click(screen.getByRole('button', { name: /提交追问/ }));
    expect(await screen.findByText(/当前状态暂时不允许追问/)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /提交追问/ }));
    expect(await screen.findByText(/提问过于频繁，请稍后再试/)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /提交追问/ }));
    expect(await screen.findByText(/你没有发起追问的权限（需要 incidents:ask）/)).toBeInTheDocument();
    expect(onSubmit).toHaveBeenCalledTimes(3);
  });

  it('重复提交（duplicate）时展示服务端已识别重复的说明', async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn(async () => ({
      run_id: 'run-1',
      status: 'queued',
      duplicate: true,
    }));
    render(<AskForm onSubmit={onSubmit} />);
    await user.type(screen.getByLabelText('追问内容'), '重复的问题');
    await user.click(screen.getByRole('button', { name: /提交追问/ }));
    expect(await screen.findByText('该追问此前已提交')).toBeInTheDocument();
    expect(screen.getByText(/已返回同一轮调查/)).toBeInTheDocument();
  });

  it('输入长度上限与提示文案只涉及只读调查', () => {
    render(<AskForm onSubmit={vi.fn()} />);
    expect(screen.getByLabelText('追问内容')).toHaveAttribute('maxlength', String(MAX_QUESTION_LENGTH));
    expect(screen.getAllByText(/只读/).length).toBeGreaterThan(0);
    expect(screen.getByRole('button', { name: /提交追问/ })).toBeEnabled();
    // 不存在任何执行/审批类按钮
    const labels = screen.getAllByRole('button').map((button) => button.textContent ?? '');
    for (const label of labels) {
      expect(label).not.toMatch(/执行|修复|批准|审批|同意|回滚/);
    }
  });
});

describe('FeedbackForm：报告反馈', () => {
  it('未选择必选项时阻止提交并提示', async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    render(<FeedbackForm reportId="rep-001" onSubmit={onSubmit} />);

    await user.click(screen.getByRole('button', { name: /提交反馈/ }));

    expect(await screen.findByText('请选择结论是否正确。')).toBeInTheDocument();
    expect(screen.getByText('请选择证据是否有帮助。')).toBeInTheDocument();
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByRole('radio', { name: '正确' })).toHaveFocus();
  });

  it('提交完整 payload 并在成功后清空表单', async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn(async (_payload: FeedbackPayload): Promise<FeedbackResponse> => ({ id: 'fb-001' }));
    render(<FeedbackForm reportId="rep-001" onSubmit={onSubmit} />);

    await user.click(screen.getByRole('radio', { name: '正确' }));
    await user.click(screen.getByRole('radio', { name: '有帮助' }));
    await user.type(screen.getByLabelText('补充说明（可选）'), '  希望补充连接池指标  ');
    await user.click(screen.getByRole('button', { name: /提交反馈/ }));

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    const payload = onSubmit.mock.calls[0][0] as FeedbackPayload;
    expect(payload).toEqual({
      report_id: 'rep-001',
      conclusion_correct: 'yes',
      evidence_useful: 'yes',
      comment: '希望补充连接池指标',
    });

    expect(await screen.findByText('反馈已提交')).toBeInTheDocument();
    expect(screen.getByText('fb-001')).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: '正确' })).not.toBeChecked();
    expect(screen.getByRole('radio', { name: '有帮助' })).not.toBeChecked();
    expect(screen.getByLabelText('补充说明（可选）')).toHaveValue('');
  });

  it('支持“不正确/没有帮助/不确定”，未填写评论时不发送 comment 字段', async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn(async (_payload: FeedbackPayload): Promise<FeedbackResponse> => ({ id: 'fb-002' }));
    render(<FeedbackForm reportId="rep-002" onSubmit={onSubmit} />);

    await user.click(screen.getAllByRole('radio', { name: '不确定' })[0]);
    await user.click(screen.getByRole('radio', { name: '没有帮助' }));
    await user.click(screen.getByRole('button', { name: /提交反馈/ }));

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    const payload = onSubmit.mock.calls[0][0] as FeedbackPayload;
    expect(payload).toEqual({
      report_id: 'rep-002',
      conclusion_correct: 'unsure',
      evidence_useful: 'no',
    });
    expect(payload).not.toHaveProperty('comment');
  });

  it('403 与其它错误给出对应提示且不清空已填内容', async () => {
    const user = userEvent.setup();
    const onSubmit = vi
      .fn()
      .mockRejectedValueOnce(apiError(403, 'FORBIDDEN', '缺少 incidents:feedback 权限'))
      .mockRejectedValueOnce(apiError(500, 'INTERNAL_ERROR', '反馈服务暂时不可用'));
    render(<FeedbackForm reportId="rep-001" onSubmit={onSubmit} />);

    await user.click(screen.getByRole('radio', { name: '不正确' }));
    await user.click(screen.getAllByRole('radio', { name: '不确定' })[1]);
    await user.type(screen.getByLabelText('补充说明（可选）'), '实际根因不同');
    await user.click(screen.getByRole('button', { name: /提交反馈/ }));

    expect(await screen.findByText(/你没有提交反馈的权限（需要 incidents:feedback）/)).toBeInTheDocument();
    expect(screen.getByLabelText('补充说明（可选）')).toHaveValue('实际根因不同');

    await user.click(screen.getByRole('button', { name: /提交反馈/ }));
    expect(await screen.findByText('反馈服务暂时不可用')).toBeInTheDocument();
    expect(onSubmit).toHaveBeenCalledTimes(2);
    expect(screen.getByLabelText('补充说明（可选）')).toHaveValue('实际根因不同');
  });

  it('说明文案明确反馈只记录、不修改报告、不触发动作', () => {
    render(<FeedbackForm reportId="rep-001" onSubmit={vi.fn()} />);
    expect(screen.getByRole('heading', { name: '报告反馈' })).toBeInTheDocument();
    expect(screen.getByText(/不会直接修改当前报告/)).toBeInTheDocument();
    expect(screen.getByText(/反馈只追加记录/)).toBeInTheDocument();
    const labels = screen.getAllByRole('button').map((button) => button.textContent ?? '');
    for (const label of labels) {
      expect(label).not.toMatch(/执行|修复|批准|审批|同意|回滚/);
    }
  });
});
