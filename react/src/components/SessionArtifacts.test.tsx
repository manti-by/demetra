import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, act } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import '@testing-library/jest-dom/vitest';
import { SessionArtifacts, type SessionArtifactsHandle } from './SessionArtifacts';
import { createRef } from 'react';

const mockSessionWithPrLink = {
  task_id: 'TASK-123',
  session_id: 'session-abc',
  name: 'Test Task',
  build_plan: '1. Step one\n2. Step two\n3. Step three',
  posted_to_linear: true,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T01:00:00Z',
  step: 'completed',
  pr_link: 'https://github.com/owner/repo/pull/42',
  linear_link: 'https://linear.app/manti-by/issue/MNT-123',
  research_report: null,
};

const mockSessionWithBuildPlanOnly = {
  ...mockSessionWithPrLink,
  pr_link: null,
};

const mockSessionWithResearchReportOnly = {
  ...mockSessionWithPrLink,
  pr_link: null,
  build_plan: null,
  linear_link: null,
  session_id: '',
  research_report: '## Research Report\n\nFindings body.',
};

const mockSessionWithAllArtifacts = {
  ...mockSessionWithPrLink,
  research_report: '## Research Report\n\nFindings body.',
};

const mockSessionWithTestPlanOnly = {
  ...mockSessionWithPrLink,
  pr_link: null,
  build_plan: null,
  research_report: null,
  linear_link: null,
  session_id: '',
  test_plan: '1. Verify first check\n2. Verify second check',
};

const mockSessionWithEveryArtifact = {
  ...mockSessionWithAllArtifacts,
  test_plan: '1. Verify first check\n2. Verify second check',
};

const mockSessionWithoutArtifacts = {
  ...mockSessionWithPrLink,
  pr_link: null,
  build_plan: null,
  test_plan: null,
  research_report: null,
  linear_link: null,
  session_id: '',
  has_history: false,
};

const mockSessionWithHistoryOnly = {
  ...mockSessionWithPrLink,
  pr_link: null,
  build_plan: null,
  research_report: null,
  linear_link: null,
  session_id: 'session-abc',
};

const ARTIFACT_LABELS = [
  'Linear Issue',
  'Pull Request',
  'Build Plan',
  'Research Report',
  'Test Plan',
  'History',
];

const LEGACY_VIEW_LABELS = [
  'View Linear Issue',
  'View Pull Request',
  'View Build Plan',
  'View Research Report',
  'View Test Plan',
  'View History',
];

const FRONTEND_SOURCES = import.meta.glob('../**/*.{ts,tsx}', {
  query: '?raw',
  import: 'default',
  eager: true,
}) as Record<string, string>;

vi.mock(new URL('../services/api.ts', import.meta.url).pathname, () => ({
  getSessionHistory: vi.fn(),
}));

import { getSessionHistory } from '../services/api';
import type { SessionHistoryResponse } from '../services/api';

const HISTORY_PAYLOAD: SessionHistoryResponse = {
  total: {
    length: 500,
    input_tokens: 200,
    output_tokens: 200,
    reasoning_tokens: 50,
    cache_read_tokens: 25,
    cache_write_tokens: 25,
    cost: 0.0125,
  },
  tool_usage: [{ name: 'bash', calls: 2, succeeded: 2, failed: 0, duration_ms: 20 }],
  history: [
    {
      id: 'h1',
      session_id: 'session-abc',
      task_id: 'TASK-123',
      agent_session_id: 'agent-session-1',
      kind: 'invocation',
      step: 'plan',
      created_at: new Date().toISOString(),
      length: 500,
      input_tokens: 200,
      output_tokens: 200,
      reasoning_tokens: 50,
      cache_read_tokens: 25,
      cache_write_tokens: 25,
      context_tokens: null,
      cost: null,
      model: null,
      agent: 'opencode',
      message: null,
    },
  ],
};

describe('SessionArtifacts', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders empty container when taskId is null', () => {
    const { container } = render(<SessionArtifacts taskId={null} sessions={[]} />);
    expect(container.firstChild).toBeInTheDocument();
    expect(container.firstChild).toHaveClass('session-artifacts');
  });

  it('renders empty container when session has no artifacts', () => {
    const { container } = render(
      <SessionArtifacts taskId="TASK-123" sessions={[mockSessionWithoutArtifacts]} />,
    );
    expect(container.firstChild).toBeInTheDocument();
    expect(container.firstChild).toHaveClass('session-artifacts');
  });

  it('renders the Pull Request link without a View prefix', () => {
    render(
      <SessionArtifacts taskId="TASK-123" sessions={[mockSessionWithPrLink]} />,
    );

    const link = screen.getByRole('link', { name: 'Pull Request' });
    expect(link).toBeInTheDocument();
    expect(link).toHaveAttribute('href', 'https://github.com/owner/repo/pull/42');
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    expect(screen.queryByRole('link', { name: 'View Pull Request' })).not.toBeInTheDocument();
  });

  it('renders the Linear Issue link without a View prefix', () => {
    render(
      <SessionArtifacts taskId="TASK-123" sessions={[mockSessionWithPrLink]} />,
    );

    const link = screen.getByRole('link', { name: 'Linear Issue' });
    expect(link).toBeInTheDocument();
    expect(link).toHaveAttribute('href', 'https://linear.app/manti-by/issue/MNT-123');
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    expect(screen.queryByRole('link', { name: 'View Linear Issue' })).not.toBeInTheDocument();
  });

  it('renders the Build Plan link without a View prefix', () => {
    render(
      <SessionArtifacts taskId="TASK-123" sessions={[mockSessionWithBuildPlanOnly]} />,
    );

    const link = screen.getByRole('link', { name: 'Build Plan' });
    expect(link).toBeInTheDocument();
    expect(link.tagName).toBe('A');
    expect(screen.queryByRole('link', { name: 'View Build Plan' })).not.toBeInTheDocument();
  });

  it('renders the Research Report link without a View prefix', () => {
    render(
      <SessionArtifacts taskId="TASK-123" sessions={[mockSessionWithResearchReportOnly]} />,
    );

    const link = screen.getByRole('link', { name: 'Research Report' });
    expect(link).toBeInTheDocument();
    expect(link.tagName).toBe('A');
    expect(screen.queryByRole('link', { name: 'View Research Report' })).not.toBeInTheDocument();
  });

  it('renders the Test Plan link without a View prefix', () => {
    render(
      <SessionArtifacts taskId="TASK-123" sessions={[mockSessionWithTestPlanOnly]} />,
    );

    const link = screen.getByRole('link', { name: 'Test Plan' });
    expect(link).toBeInTheDocument();
    expect(link.tagName).toBe('A');
    expect(screen.queryByRole('link', { name: 'View Test Plan' })).not.toBeInTheDocument();
  });

  it('does not render the Research Report link when research_report is null', () => {
    const session = { ...mockSessionWithEveryArtifact, research_report: null };
    render(<SessionArtifacts taskId="TASK-123" sessions={[session]} />);

    expect(screen.queryByRole('link', { name: 'Research Report' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'View Research Report' })).not.toBeInTheDocument();
  });

  it('renders research plan link alongside other artifact links', () => {
    render(
      <SessionArtifacts taskId="TASK-123" sessions={[mockSessionWithAllArtifacts]} />,
    );

    expect(screen.getByRole('link', { name: 'Research Report' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Build Plan' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'History' })).toBeInTheDocument();
  });

  it('does not render the Pull Request link when pr_link is null', () => {
    const session = { ...mockSessionWithEveryArtifact, pr_link: null };
    render(<SessionArtifacts taskId="TASK-123" sessions={[session]} />);

    expect(screen.queryByRole('link', { name: 'Pull Request' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'View Pull Request' })).not.toBeInTheDocument();
  });

  it('does not render the Linear Issue link when linear_link is null', () => {
    const session = { ...mockSessionWithEveryArtifact, linear_link: null };
    render(<SessionArtifacts taskId="TASK-123" sessions={[session]} />);

    expect(screen.queryByRole('link', { name: 'Linear Issue' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'View Linear Issue' })).not.toBeInTheDocument();
  });

  it('does not render the Test Plan link when test_plan is null', () => {
    const session = { ...mockSessionWithEveryArtifact, test_plan: null };
    render(<SessionArtifacts taskId="TASK-123" sessions={[session]} />);

    expect(screen.queryByRole('link', { name: 'Test Plan' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'View Test Plan' })).not.toBeInTheDocument();
  });

  it('renders the History link when session has session_id', () => {
    render(
      <SessionArtifacts taskId="TASK-123" sessions={[mockSessionWithPrLink]} />,
    );

    const link = screen.getByRole('link', { name: 'History' });
    expect(link).toBeInTheDocument();
    expect(link.tagName).toBe('A');
    expect(screen.queryByRole('link', { name: 'View History' })).not.toBeInTheDocument();
  });

  it('opens history modal on link click', async () => {
    const user = userEvent.setup();
    vi.mocked(getSessionHistory).mockResolvedValue(HISTORY_PAYLOAD);

    render(
      <SessionArtifacts taskId="TASK-123" sessions={[mockSessionWithPrLink]} />,
    );

    const link = screen.getByRole('link', { name: 'History' });
    await user.click(link);

    expect(screen.getByRole('heading', { name: 'Session History [BETA]' })).toBeInTheDocument();
    expect(screen.getByText('plan')).toBeInTheDocument();
    expect(screen.getByText('Total Tokens')).toBeInTheDocument();
    expect(screen.getByText('Tool Usage')).toBeInTheDocument();
    expect(vi.mocked(getSessionHistory)).toHaveBeenCalledTimes(1);
    expect(vi.mocked(getSessionHistory).mock.calls[0][0]).toBe('TASK-123');
    expect(screen.queryByRole('link', { name: 'View History' })).not.toBeInTheDocument();
  });

  it('opens history for a step through the imperative handle and focuses the latest match', async () => {
    vi.mocked(getSessionHistory).mockResolvedValue({
      total: {
        length: 0,
        input_tokens: 0,
        output_tokens: 0,
        reasoning_tokens: 0,
        cache_read_tokens: 0,
        cache_write_tokens: 0,
        cost: 0,
      },
      tool_usage: [],
      history: [
        { id: 'first', session_id: 'session-abc', task_id: 'TASK-123', agent_session_id: null, kind: 'step', step: 'build', created_at: '2026-01-01T00:00:00Z', length: null, input_tokens: null, output_tokens: null, reasoning_tokens: null, cache_read_tokens: null, cache_write_tokens: null, context_tokens: null, cost: null, model: null, agent: null, message: null },
        { id: 'second', session_id: 'session-abc', task_id: 'TASK-123', agent_session_id: null, kind: 'step', step: 'build', created_at: '2026-01-02T00:00:00Z', length: null, input_tokens: null, output_tokens: null, reasoning_tokens: null, cache_read_tokens: null, cache_write_tokens: null, context_tokens: null, cost: null, model: null, agent: null, message: null },
      ],
    });
    const ref = createRef<SessionArtifactsHandle>();

    render(
      <SessionArtifacts ref={ref} taskId="TASK-123" sessions={[mockSessionWithPrLink]} />,
    );

    let matched: boolean | undefined;
    act(() => {
      matched = ref.current?.openHistoryForStep('build') ?? false;
    });

    expect(matched).toBe(true);
    const cards = await screen.findAllByText('build');
    expect(cards).toHaveLength(2);
    const renderedCards = document.querySelectorAll('.session-history-card');
    expect(renderedCards[0].getAttribute('data-open')).toBe('false');
    expect(renderedCards[1].getAttribute('data-open')).toBe('true');
  });

  it('does not render the History link when session_id is empty and has_history is false', () => {
    const noHistory = { ...mockSessionWithEveryArtifact, session_id: '', has_history: false };
    render(<SessionArtifacts taskId="TASK-123" sessions={[noHistory]} />);

    expect(screen.queryByRole('link', { name: 'History' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'View History' })).not.toBeInTheDocument();
  });

  it('renders history link when session has only session_id and no other artifacts', () => {
    render(
      <SessionArtifacts taskId="TASK-123" sessions={[mockSessionWithHistoryOnly]} />,
    );

    const link = screen.getByRole('link', { name: 'History' });
    expect(link).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Build Plan' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Pull Request' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Linear Issue' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'View Build Plan' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'View Pull Request' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'View Linear Issue' })).not.toBeInTheDocument();
  });

  it('opens build plan modal on link click and closes it', async () => {
    const user = userEvent.setup();
    render(
      <SessionArtifacts taskId="TASK-123" sessions={[mockSessionWithPrLink]} />,
    );

    const link = screen.getByRole('link', { name: 'Build Plan' });
    await user.click(link);

    expect(screen.getByRole('heading', { name: 'Build Plan' })).toBeInTheDocument();
    expect(screen.getByText((content) => content.includes('Step one'))).toBeInTheDocument();

    const closeButton = screen.getByLabelText('Close');
    await user.click(closeButton);

    expect(screen.queryByRole('heading', { name: 'Build Plan' })).not.toBeInTheDocument();
  });

  it('opens research plan modal on link click and closes it', async () => {
    const user = userEvent.setup();
    render(
      <SessionArtifacts taskId="TASK-123" sessions={[mockSessionWithResearchReportOnly]} />,
    );

    const link = screen.getByRole('link', { name: 'Research Report' });
    await user.click(link);

    const headings = screen.getAllByRole('heading', { name: 'Research Report' });
    expect(headings.length).toBeGreaterThanOrEqual(1);
    expect(headings[0]).toBeInTheDocument();
    expect(screen.getByText((content) => content.includes('Findings body'))).toBeInTheDocument();

    const closeButton = screen.getByLabelText('Close');
    await user.click(closeButton);

    expect(screen.queryByRole('heading', { name: 'Research Report' })).not.toBeInTheDocument();
  });

  it('toggles the research plan modal between rendered and markdown', async () => {
    const user = userEvent.setup();
    render(
      <SessionArtifacts taskId="TASK-123" sessions={[mockSessionWithResearchReportOnly]} />,
    );

    await user.click(screen.getByRole('link', { name: 'Research Report' }));

    await user.click(screen.getByText('Show Markdown'));

    expect(screen.getByText('Show Rendered')).toBeInTheDocument();
    expect(screen.getByText((content) => content.includes('## Research Report'))).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Research Report' })).toBeInTheDocument();

    await user.click(screen.getByLabelText('Close'));

    expect(screen.queryByRole('heading', { name: 'Research Report' })).not.toBeInTheDocument();
  });

  it('opens test plan modal on link click and closes it', async () => {
    const user = userEvent.setup();
    render(
      <SessionArtifacts taskId="TASK-123" sessions={[mockSessionWithTestPlanOnly]} />,
    );

    const link = screen.getByRole('link', { name: 'Test Plan' });
    await user.click(link);

    expect(screen.getByRole('heading', { name: 'Test Plan' })).toBeInTheDocument();
    expect(screen.getByText((content) => content.includes('Verify first check'))).toBeInTheDocument();

    const closeButton = screen.getByLabelText('Close');
    await user.click(closeButton);

    expect(screen.queryByRole('heading', { name: 'Test Plan' })).not.toBeInTheDocument();
  });

  it('renders exactly six artifact links, none with a View prefix', () => {
    const { container } = render(
      <SessionArtifacts taskId="TASK-123" sessions={[mockSessionWithEveryArtifact]} />,
    );

    const artifacts = container.querySelector('.session-artifacts');
    expect(artifacts).not.toBeNull();

    const anchors = Array.from(artifacts!.querySelectorAll('a'));
    expect(anchors).toHaveLength(6);

    const labels = anchors.map((anchor) => anchor.textContent?.trim() ?? '');
    expect(labels.sort()).toEqual([...ARTIFACT_LABELS].sort());

    for (const anchor of anchors) {
      expect(anchor.textContent?.trim().toLowerCase().startsWith('view')).toBe(false);
    }
    expect(artifacts!.textContent ?? '').not.toContain('View ');

    for (const legacyLabel of LEGACY_VIEW_LABELS) {
      expect(screen.queryByRole('link', { name: legacyLabel })).not.toBeInTheDocument();
    }
    for (const label of ARTIFACT_LABELS) {
      expect(screen.getByRole('link', { name: label })).toBeInTheDocument();
    }
  });

  it('reflects PR link when sessions prop updates after initial render', () => {
    const sessionWithoutPr = { ...mockSessionWithPrLink, pr_link: null };
    const sessionWithPr = { ...mockSessionWithPrLink, pr_link: 'https://github.com/owner/repo/pull/99' };

    const { rerender } = render(
      <SessionArtifacts taskId="TASK-123" sessions={[sessionWithoutPr]} />,
    );

    expect(screen.queryByRole('link', { name: 'Pull Request' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'View Pull Request' })).not.toBeInTheDocument();

    rerender(
      <SessionArtifacts taskId="TASK-123" sessions={[sessionWithPr]} />,
    );

    const link = screen.getByRole('link', { name: 'Pull Request' });
    expect(link).toBeInTheDocument();
    expect(link).toHaveAttribute('href', 'https://github.com/owner/repo/pull/99');
    expect(screen.queryByRole('link', { name: 'View Pull Request' })).not.toBeInTheDocument();
  });

  it('renders a Copy button alongside the Show Markdown button in the build plan modal', async () => {
    const user = userEvent.setup();
    render(
      <SessionArtifacts taskId="TASK-123" sessions={[mockSessionWithPrLink]} />,
    );

    await user.click(screen.getByRole('link', { name: 'Build Plan' }));

    expect(screen.getByRole('button', { name: 'Show Markdown' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Copy' })).toBeInTheDocument();
  });

  it('copies the build plan markdown to the clipboard on click', async () => {
    const user = userEvent.setup();
    render(
      <SessionArtifacts taskId="TASK-123" sessions={[mockSessionWithPrLink]} />,
    );

    await user.click(screen.getByRole('link', { name: 'Build Plan' }));
    await user.click(screen.getByRole('button', { name: 'Copy' }));

    await expect(navigator.clipboard.readText()).resolves.toBe(mockSessionWithPrLink.build_plan);
    expect(screen.getByRole('button', { name: 'Copied!' })).toBeInTheDocument();
  });

  it('does not show Copied! when a pending copy resolves after the modal was closed', async () => {
    const user = userEvent.setup();
    let resolveWrite: (() => void) | undefined;
    const writeText = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          resolveWrite = resolve;
        }),
    );
    const originalClipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });

    try {
      render(
        <SessionArtifacts taskId="TASK-123" sessions={[mockSessionWithPrLink]} />,
      );

      await user.click(screen.getByRole('link', { name: 'Build Plan' }));
      await user.click(screen.getByRole('button', { name: 'Copy' }));

      expect(writeText).toHaveBeenCalledTimes(1);

      await user.click(screen.getByLabelText('Close'));
      await act(async () => {
        resolveWrite?.();
      });

      await user.click(screen.getByRole('link', { name: 'Build Plan' }));

      expect(screen.getByRole('button', { name: 'Copy' })).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'Copied!' })).not.toBeInTheDocument();
    } finally {
      if (originalClipboard) {
        Object.defineProperty(navigator, 'clipboard', originalClipboard);
      } else {
        Reflect.deleteProperty(navigator, 'clipboard');
      }
    }
  });

  it('keeps the Copy label when the clipboard API is unavailable', async () => {
    const user = userEvent.setup();
    const originalClipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: undefined });

    try {
      render(
        <SessionArtifacts taskId="TASK-123" sessions={[mockSessionWithPrLink]} />,
      );

      await user.click(screen.getByRole('link', { name: 'Build Plan' }));
      await user.click(screen.getByRole('button', { name: 'Copy' }));

      expect(screen.getByRole('button', { name: 'Copy' })).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'Copied!' })).not.toBeInTheDocument();
    } finally {
      if (originalClipboard) {
        Object.defineProperty(navigator, 'clipboard', originalClipboard);
      } else {
        Reflect.deleteProperty(navigator, 'clipboard');
      }
    }
  });

  it('keeps the empty states free of artifact links and View prefixes', () => {
    const { container: noTaskContainer } = render(
      <SessionArtifacts taskId={null} sessions={[]} />,
    );
    const noTaskArtifacts = noTaskContainer.querySelector('.session-artifacts');
    expect(noTaskArtifacts).not.toBeNull();
    expect(noTaskArtifacts!.querySelectorAll('a')).toHaveLength(0);
    expect(noTaskArtifacts!.textContent ?? '').not.toContain('View ');

    const { container: noMatchContainer } = render(
      <SessionArtifacts taskId="TASK-999" sessions={[mockSessionWithEveryArtifact]} />,
    );
    const noMatchArtifacts = noMatchContainer.querySelector('.session-artifacts');
    expect(noMatchArtifacts).not.toBeNull();
    expect(noMatchArtifacts!.querySelectorAll('a')).toHaveLength(0);
    expect(noMatchArtifacts!.textContent ?? '').not.toContain('View ');

    const { container: noArtifactsContainer } = render(
      <SessionArtifacts taskId="TASK-123" sessions={[mockSessionWithoutArtifacts]} />,
    );
    const noArtifacts = noArtifactsContainer.querySelector('.session-artifacts');
    expect(noArtifacts).not.toBeNull();
    expect(noArtifacts!.querySelectorAll('a')).toHaveLength(0);
    expect(noArtifacts!.textContent ?? '').not.toContain('View ');
  });
});

describe('TestArtifactLabelSweep', () => {
  it('leaves no View-prefixed artifact label anywhere in the frontend sources', () => {
    const scannedSources = Object.entries(FRONTEND_SOURCES)
      .filter(([path]) => !/\.test\.tsx?$/.test(path))
      .map(([path, source]) => ({ path, source }));

    expect(scannedSources.length).toBeGreaterThan(0);

    const scannedPaths = scannedSources.map(({ path }) => path);
    expect(scannedPaths.some((path) => path.endsWith('SessionArtifacts.tsx'))).toBe(true);
    expect(scannedPaths.some((path) => path.endsWith('StyleGuide.tsx'))).toBe(true);

    const offenders: string[] = [];
    for (const { path, source } of scannedSources) {
      for (const legacyLabel of LEGACY_VIEW_LABELS) {
        if (source.includes(legacyLabel)) {
          offenders.push(`${path}: ${legacyLabel}`);
        }
      }
    }

    expect(offenders).toEqual([]);
  });
});
