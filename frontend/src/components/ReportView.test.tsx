import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { ReportView } from './ReportView';
import { makeReport } from '../test/fakeApi';

describe('ReportView：诊断报告纯展示', () => {
  it('展示分级、摘要、结论、因果链、排除项、未确认点、下一步、局限与生成信息', () => {
    const onOpenEvidence = vi.fn();
    render(<ReportView report={makeReport()} onOpenEvidence={onOpenEvidence} />);

    expect(screen.getByRole('heading', { name: '诊断报告' })).toBeInTheDocument();
    expect(screen.getByText('高度怀疑')).toBeInTheDocument();
    expect(screen.getByText(/结论分级：高度怀疑/)).toBeInTheDocument();
    expect(screen.getByText(/现有证据指向数据库连接池耗尽/)).toBeInTheDocument();
    expect(screen.getByText(/高度怀疑数据库连接池耗尽导致请求超时/)).toBeInTheDocument();
    expect(screen.getAllByText(/连接池等待队列持续增长/).length).toBeGreaterThan(0);
    expect(screen.getByText(/近期配置变更导致连接池缩小/)).toBeInTheDocument();
    expect(screen.getByText(/最近变更仅涉及文案/)).toBeInTheDocument();
    expect(screen.getByText(/是否由连接泄漏引起尚未确认/)).toBeInTheDocument();
    expect(screen.getByText(/检查连接池配置与连接释放逻辑/)).toBeInTheDocument();
    expect(screen.getByText(/仅覆盖 14:00–14:10 时间窗/)).toBeInTheDocument();
    expect(screen.getByText(/development-fixture-model/)).toBeInTheDocument();
    expect(screen.getByText(/report-v1/)).toBeInTheDocument();
    expect(screen.getByText(/1\.0\.0/)).toBeInTheDocument();
    expect(screen.getByText('校验器未报告警告')).toBeInTheDocument();
    expect(screen.getByText(/工作台不会执行任何步骤/)).toBeInTheDocument();
    // 引用 ev-001 的模拟/夹具标记必须显著呈现
    expect(screen.getAllByText('模拟 / 夹具证据').length).toBeGreaterThan(0);
    expect(screen.getByText('证据来源限制')).toBeInTheDocument();
    expect(onOpenEvidence).not.toHaveBeenCalled();
  });

  it('点击证据引用、因果链证据 chip 与证据卡片都会回调 evidence_id', async () => {
    const user = userEvent.setup();
    const onOpenEvidence = vi.fn();
    render(<ReportView report={makeReport()} onOpenEvidence={onOpenEvidence} />);

    await user.click(screen.getByRole('button', { name: /查看证据详情：logs\.search（ev-001）/ }));
    expect(onOpenEvidence).toHaveBeenLastCalledWith('ev-001');

    await user.click(screen.getByRole('button', { name: /查看证据详情：git\.log（ev-002）/ }));
    expect(onOpenEvidence).toHaveBeenLastCalledWith('ev-002');

    await user.click(screen.getByRole('button', { name: /查看证据：logs\.search（ev-001）/ }));
    expect(onOpenEvidence).toHaveBeenLastCalledWith('ev-001');
    expect(onOpenEvidence).toHaveBeenCalledTimes(3);
  });

  it('模型/工具内容按纯文本渲染：恶意 HTML 不会变成 DOM 节点', () => {
    const hostile = '<img src=x onerror="window.__reportXss = true"><script>window.__reportXss = true</script>';
    const report = makeReport({
      summary: `摘要注入测试 ${hostile}`,
      conclusion: `结论注入测试 ${hostile}`,
      causal_chain: [{ claim: `断言注入测试 <b onclick="alert(1)">加粗</b>`, evidence_ids: ['ev-001'] }],
      exclusions: [{ candidate: `候选原因 ${hostile}`, reason: '原因 <iframe src="https://evil.example"></iframe>', evidence_ids: [] }],
      unconfirmed: [`<svg onload="alert(1)">未确认</svg>`],
      next_steps: [`<a href="javascript:alert(1)">下一步</a>`],
      limitations: [`<style>body{display:none}</style>局限`],
      validator: { version: '1.0.0', warnings: [`<img src=x onerror=alert(1)>警告`] },
      evidence_refs: [
        {
          evidence_id: 'ev-x',
          source_system: '<b>source</b>',
          tool_name: '<i>tool</i>',
          resource: 'res',
          version: 'v1',
          observed_at: '2026-12-19T14:06:00Z',
          is_cached: false,
          is_stale: false,
          is_simulated: false,
          degraded: false,
          excerpt: '<img src=x onerror=alert(1)>',
        },
      ],
    });

    const { container } = render(<ReportView report={report} onOpenEvidence={vi.fn()} />);

    // 页面中只应存在图标 SVG；注入的 img/script/iframe/style 等均不应被解析成节点。
    expect(container.querySelectorAll('img')).toHaveLength(0);
    expect(container.querySelectorAll('script')).toHaveLength(0);
    expect(container.querySelectorAll('iframe')).toHaveLength(0);
    expect(container.querySelectorAll('style')).toHaveLength(0);
    expect(container.querySelectorAll('a[href^="javascript"]')).toHaveLength(0);
    expect((window as unknown as { __reportXss?: boolean }).__reportXss).toBeUndefined();

    // 原始文本仍可读
    expect(screen.getByText(/摘要注入测试/).textContent).toContain('<img src=x onerror=');
    expect(screen.getByText(/候选原因/).textContent).toContain('<script>');
    expect(screen.getByText(/<img src=x onerror=alert\(1\)>警告/).textContent).toContain(
      '<img src=x onerror=alert(1)>',
    );
    expect(screen.getByRole('button', { name: /查看证据详情/ })).toBeInTheDocument();
  });

  it('证据不足的报告展示对应分级与空集合占位', () => {
    render(
      <ReportView
        report={makeReport({
          id: 'rep-insufficient',
          status: 'insufficient_evidence',
          evidence_refs: [],
          causal_chain: [],
          exclusions: [],
          unconfirmed: [],
          next_steps: [],
          limitations: [],
          summary: '',
          conclusion: '',
        })}
        onOpenEvidence={vi.fn()}
      />,
    );
    expect(screen.getAllByText('证据不足').length).toBeGreaterThan(0);
    expect(screen.getByText(/报告未提供摘要/)).toBeInTheDocument();
    expect(screen.getByText(/报告未提供结论文本/)).toBeInTheDocument();
    expect(screen.getByText(/报告未列出因果链/)).toBeInTheDocument();
    expect(screen.getByText(/报告未列出排除项/)).toBeInTheDocument();
    expect(screen.getByText(/报告未附带证据引用/)).toBeInTheDocument();
    expect(screen.queryByText('已确认')).not.toBeInTheDocument();
  });

  it('已确认报告展示校验警告与无引用证据提示', () => {
    render(
      <ReportView
        report={makeReport({
          status: 'confirmed',
          evidence_refs: [],
          validator: { version: '1.2.0', warnings: ['未发现阻断性问题', '证据窗口较短'] },
        })}
        onOpenEvidence={vi.fn()}
      />,
    );
    expect(screen.getAllByText('已确认').length).toBeGreaterThan(0);
    expect(screen.getByText(/校验警告（2）/)).toBeInTheDocument();
    expect(screen.getByText('未发现阻断性问题')).toBeInTheDocument();
    expect(screen.getByText('证据窗口较短')).toBeInTheDocument();
    expect(screen.getByText(/报告未附带证据引用/)).toBeInTheDocument();
    // 已确认报告的默认描述
    expect(screen.getByText(/结论已由本轮调查证据确认/)).toBeInTheDocument();
  });

  it('缺少校验器/生成信息时给出占位而不是崩溃', () => {
    render(
      <ReportView
        report={makeReport({ validator: null, generated_by: null, evidence_refs: [] })}
        onOpenEvidence={vi.fn()}
      />,
    );
    expect(screen.getByText(/报告未附带校验器信息/)).toBeInTheDocument();
    expect(screen.getAllByText('—').length).toBeGreaterThan(0);
  });
});
