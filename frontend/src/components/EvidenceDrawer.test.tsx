import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { ApiError } from '../api/http';
import type { EvidenceDetail } from '../api/types';
import { EvidenceDrawer } from './EvidenceDrawer';
import { evidenceRefs, makeEvidenceDetail } from '../test/fakeApi';

function apiError(status: number, code: string, message: string): ApiError {
  return new ApiError({ status, code, message, requestId: 'req-evidence-test' });
}

describe('EvidenceDrawer：证据详情抽屉', () => {
  it('加载证据并展示内容、查询条件、元数据、分类与哈希', async () => {
    const loader = vi.fn(async () => makeEvidenceDetail('ev-001'));
    const onClose = vi.fn();
    render(
      <EvidenceDrawer
        incidentId="inc-001"
        evidenceId="ev-001"
        reference={evidenceRefs[0]}
        onClose={onClose}
        loadEvidence={loader}
      />,
    );

    expect(screen.getByRole('dialog', { name: 'logs.search' })).toBeInTheDocument();
    expect(await screen.findByText(/Connection is not available/)).toBeInTheDocument();

    expect(loader).toHaveBeenCalledTimes(1);
    expect(loader.mock.calls[0].slice(0, 2)).toEqual(['inc-001', 'ev-001']);

    const dialog = screen.getByRole('dialog', { name: 'logs.search' });
    expect(within(dialog).getByText(/loki:\/\/production\/payment-service/)).toBeInTheDocument();
    expect(within(dialog).getByText('内部（internal）')).toBeInTheDocument();
    expect(within(dialog).getByText('payment-service · production')).toBeInTheDocument();
    expect(within(dialog).getByText(/sha256:4f8a2c1d/)).toBeInTheDocument();
    expect(within(dialog).getByText(/"line_count": 2/)).toBeInTheDocument();
    expect(within(dialog).getByText(/"service": "payment-service"/)).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: '复制内容' })).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: '复制哈希' })).toBeInTheDocument();
    // 夹具证据需明确警示
    expect(within(dialog).getAllByText('模拟 / 夹具证据').length).toBeGreaterThan(0);
    expect(within(dialog).getByText(/仅用于开发验证/)).toBeInTheDocument();
    expect(within(dialog).getByText(/仅以纯文本展示/)).toBeInTheDocument();
    expect(within(dialog).queryByText(/证据时效或完整性受限/)).not.toBeInTheDocument();
  });

  it('证据内容按纯文本渲染，不解析其中的 HTML', async () => {
    const hostile = '<img src=x onerror="window.__evidenceXss = true"><script>window.__evidenceXss = true</script>';
    const loader = vi.fn(async (): Promise<EvidenceDetail> => ({
      ...makeEvidenceDetail('ev-001'),
      content: hostile,
      metadata: { note: hostile },
    }));
    render(
      <EvidenceDrawer
        incidentId="inc-001"
        evidenceId="ev-001"
        onClose={vi.fn()}
        loadEvidence={loader}
      />,
    );

    const content = await screen.findByLabelText('证据原文（纯文本）');
    expect(content.tagName).toBe('PRE');
    expect(content.textContent).toBe(hostile);

    const dialog = screen.getByRole('dialog');
    expect(within(dialog).queryByRole('img')).not.toBeInTheDocument();
    expect(dialog.querySelector('script')).toBeNull();
    expect((window as unknown as { __evidenceXss?: boolean }).__evidenceXss).toBeUndefined();
  });

  it('403 展示无权查看且不泄露证据内容', async () => {
    const loader = vi.fn(async () => {
      throw apiError(403, 'FORBIDDEN', '无权访问该证据');
    });
    render(
      <EvidenceDrawer
        incidentId="inc-001"
        evidenceId="ev-001"
        reference={evidenceRefs[0]}
        onClose={vi.fn()}
        loadEvidence={loader}
      />,
    );

    expect(await screen.findByText('无权查看该证据')).toBeInTheDocument();
    expect(screen.queryByText(/Connection is not available/)).not.toBeInTheDocument();
    expect(screen.queryByText(/evidenceXss/)).not.toBeInTheDocument();
    expect(screen.getByText(/错误码 FORBIDDEN/)).toBeInTheDocument();
  });

  it('404 展示证据不存在/不属于当前事件', async () => {
    const loader = vi.fn(async () => {
      throw apiError(404, 'EVIDENCE_NOT_FOUND', '证据不存在');
    });
    render(
      <EvidenceDrawer incidentId="inc-001" evidenceId="ev-404" onClose={vi.fn()} loadEvidence={loader} />,
    );
    expect(await screen.findByText('未找到该证据')).toBeInTheDocument();
    expect(screen.getByText(/不属于当前事件与本轮调查/)).toBeInTheDocument();
  });

  it('一般错误可重试，重试成功后展示内容', async () => {
    const user = userEvent.setup();
    const loader = vi
      .fn()
      .mockRejectedValueOnce(apiError(500, 'INTERNAL_ERROR', '证据服务暂时不可用'))
      .mockResolvedValueOnce(makeEvidenceDetail('ev-001'));
    render(
      <EvidenceDrawer incidentId="inc-001" evidenceId="ev-001" onClose={vi.fn()} loadEvidence={loader} />,
    );

    expect(await screen.findByText('证据加载失败')).toBeInTheDocument();
    expect(screen.getByText(/证据服务暂时不可用/)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /重试/ }));
    expect(await screen.findByText(/Connection is not available/)).toBeInTheDocument();
    expect(loader).toHaveBeenCalledTimes(2);
  });

  it('支持关闭按钮与 Escape 关闭', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(
      <EvidenceDrawer
        incidentId="inc-001"
        evidenceId="ev-001"
        onClose={onClose}
        loadEvidence={vi.fn(async () => makeEvidenceDetail('ev-001'))}
      />,
    );
    await screen.findByText(/Connection is not available/);

    await user.click(screen.getByRole('button', { name: '关闭证据详情' }));
    expect(onClose).toHaveBeenCalledTimes(1);

    await user.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it('陈旧/降级证据展示时效与完整性警示', async () => {
    const loader = vi.fn(async (): Promise<EvidenceDetail> => ({
      ...makeEvidenceDetail('ev-002'),
      is_simulated: false,
      is_stale: true,
      degraded: true,
    }));
    render(
      <EvidenceDrawer incidentId="inc-001" evidenceId="ev-002" onClose={vi.fn()} loadEvidence={loader} />,
    );
    expect(await screen.findByText('证据时效或完整性受限')).toBeInTheDocument();
    expect(screen.getByText(/陈旧缓存，可能无法反映当前状态/)).toBeInTheDocument();
    expect(screen.getByText(/工具在降级状态下返回了该证据/)).toBeInTheDocument();
    await waitFor(() => expect(loader).toHaveBeenCalledTimes(1));
  });
});
