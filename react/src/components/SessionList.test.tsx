import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, within, waitFor, act } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { SessionList } from './SessionList';
import { getLiveSessionIds, getSessions, type Session } from '../services/api';

vi.mock(new URL('../services/api.ts', import.meta.url).pathname, () => ({
  getSessions: vi.fn().mockResolvedValue([]),
  getLiveSessionIds: vi.fn().mockResolvedValue([]),
  deleteSession: vi.fn(),
}));

vi.mock('react-router-dom', () => ({
  useNavigate: () => vi.fn(),
}));

const daysAgo = (days: number): string =>
  new Date(Date.now() - days * 24 * 60 * 60 * 1000).toISOString();

const makeSession = (overrides: Partial<Session>): Session => ({
  task_id: 'task-1',
  session_id: 'sess-1',
  name: 'Session',
  build_plan: null,
  posted_to_linear: false,
  created_at: daysAgo(1),
  updated_at: daysAgo(1),
  step: 'build',
  pr_link: null,
  linear_link: null,
  research_report: null,
  ...overrides,
});

describe('SessionList', () => {
  beforeEach(() => {
    vi.mocked(getLiveSessionIds).mockReset();
    vi.mocked(getLiveSessionIds).mockResolvedValue([]);
  });

  it('renders without crashing', () => {
    render(
      <SessionList
        onSelectSession={vi.fn()}
        selectedTaskId={null}
        sessions={[]}
        setSessions={vi.fn()}
      />,
    );
    expect(screen.getByAltText('Loading...')).toBeInTheDocument();
  });

  it('renders session items as keyboard-operable buttons', async () => {
    const sessions = [makeSession({ name: 'Keyboard Session' })];
    vi.mocked(getSessions).mockResolvedValue(sessions);
    const onSelectSession = vi.fn();

    render(
      <SessionList
        onSelectSession={onSelectSession}
        selectedTaskId={null}
        sessions={sessions}
        setSessions={vi.fn()}
      />,
    );

    const button = await screen.findByRole('button', {
      name: 'Select session Keyboard Session',
    });
    fireEvent.click(button);
    expect(onSelectSession).toHaveBeenCalledWith('task-1');
  });

  it('refreshes relative times without replacing unchanged sessions', async () => {
    vi.useFakeTimers();
    try {
      const base = new Date('2026-01-01T00:00:00Z').getTime();
      vi.setSystemTime(base);
      const sessions = [makeSession({ created_at: new Date(base).toISOString() })];
      vi.mocked(getSessions).mockResolvedValue(sessions);
      const setSessions = vi.fn();

      render(
        <SessionList
          onSelectSession={vi.fn()}
          selectedTaskId={null}
          sessions={sessions}
          setSessions={setSessions}
        />,
      );

      await act(async () => {
        await Promise.resolve();
      });
      expect(screen.getByText('Just now')).toBeInTheDocument();

      await act(async () => {
        vi.advanceTimersByTime(60_000);
      });
      expect(screen.getByText('1m ago')).toBeInTheDocument();
      const pollUpdater = setSessions.mock.calls[1]?.[0];
      expect(typeof pollUpdater === 'function' && pollUpdater(sessions)).toBe(sessions);
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps the existing sessions array when a poll returns unchanged data', async () => {
    const sessions = [makeSession({ name: 'Unchanged Session' })];
    vi.mocked(getSessions).mockResolvedValue(sessions.map((session) => ({ ...session })));
    const setSessions = vi.fn();

    render(
      <SessionList
        onSelectSession={vi.fn()}
        selectedTaskId={null}
        sessions={sessions}
        setSessions={setSessions}
      />,
    );

    await waitFor(() => expect(setSessions).toHaveBeenCalled());
    const updater = setSessions.mock.calls[0][0];

    expect(typeof updater === 'function' && updater(sessions)).toBe(sessions);
  });

  it('displays sessions with step styling', () => {
    const sessions = [
      {
        task_id: 'task-1',
        session_id: 'sess-1',
        name: 'Test Session',
        build_plan: null,
        posted_to_linear: false,
        created_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-01T00:00:00Z',
        step: 'build',
        pr_link: null,
        linear_link: null,
        research_report: null,
      },
    ];

    vi.mocked(getSessions).mockResolvedValue(sessions);

    render(
      <SessionList
        onSelectSession={vi.fn()}
        selectedTaskId={null}
        sessions={sessions}
        setSessions={vi.fn()}
      />,
    );

    expect(screen.getByText('Test Session')).toBeInTheDocument();
    expect(screen.getByText('build')).toBeInTheDocument();
  });

  it('renders session type, project and labels without the build plan', () => {
    const sessions = [
      {
        task_id: 'task-chat',
        session_id: 'sess-chat',
        name: 'Chat session',
        build_plan: 'hidden build plan',
        posted_to_linear: false,
        created_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-01T00:00:00Z',
        step: 'build',
        pr_link: null,
        linear_link: null,
        research_report: null,
        kind: 'chat',
        chat_id: 12,
        tags: ['Backend', 'Research'],
        project_name: 'demetra',
      },
    ];

    render(
      <SessionList
        onSelectSession={vi.fn()}
        selectedTaskId={null}
        sessions={sessions}
        setSessions={vi.fn()}
      />,
    );

    expect(screen.getByText('C')).toBeInTheDocument();
    expect(screen.getByText('build')).toBeInTheDocument();
    expect(screen.getByText('Chat session')).toBeInTheDocument();
    const item = screen.getByText('Chat session').closest('.session-item') as HTMLElement;
    expect(within(item).getByText('demetra')).toBeInTheDocument();
    expect(within(item).getByText('Backend')).toBeInTheDocument();
    expect(within(item).getByText('Research')).toBeInTheDocument();
    expect(screen.queryByText('hidden build plan')).not.toBeInTheDocument();
  });

  it('labels sessions without a chat as L', () => {
    const sessions = [
      {
        task_id: 'task-linear',
        session_id: 'sess-linear',
        name: 'Linear session',
        build_plan: null,
        posted_to_linear: false,
        created_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-01T00:00:00Z',
        step: 'completed',
        pr_link: null,
        linear_link: null,
        research_report: null,
      },
    ];

    render(
      <SessionList
        onSelectSession={vi.fn()}
        selectedTaskId={null}
        sessions={sessions}
        setSessions={vi.fn()}
      />,
    );

    expect(screen.getByText('L')).toBeInTheDocument();
    expect(screen.queryByText('C')).not.toBeInTheDocument();
    expect(screen.getByText('completed')).toBeInTheDocument();
  });

  it('uses onAutoSelectSession for the initial selection and onSelectSession for clicks', async () => {
    const sessions = [makeSession({ task_id: 'task-1', name: 'Initial Session' })];
    vi.mocked(getSessions).mockResolvedValue(sessions);
    const onSelectSession = vi.fn();
    const onAutoSelectSession = vi.fn();

    render(
      <SessionList
        onSelectSession={onSelectSession}
        onAutoSelectSession={onAutoSelectSession}
        selectedTaskId={null}
        sessions={sessions}
        setSessions={vi.fn()}
      />,
    );

    await waitFor(() => expect(onAutoSelectSession).toHaveBeenCalledWith('task-1'));
    expect(onSelectSession).not.toHaveBeenCalled();

    fireEvent.click(screen.getByText('Initial Session'));

    expect(onSelectSession).toHaveBeenCalledWith('task-1');
  });

  it('updates session step when sessions prop changes', () => {
    const sessions = [
      {
        task_id: 'task-1',
        session_id: 'sess-1',
        name: 'Test Session',
        build_plan: null,
        posted_to_linear: false,
        created_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-01T00:00:00Z',
        step: 'initial',
        pr_link: null,
        linear_link: null,
        research_report: null,
      },
    ];

    vi.mocked(getSessions).mockResolvedValue(sessions);

    const { rerender } = render(
      <SessionList
        onSelectSession={vi.fn()}
        selectedTaskId={null}
        sessions={sessions}
        setSessions={vi.fn()}
      />,
    );

    expect(screen.getByText('initial')).toBeInTheDocument();

    // Simulate status update via prop change
    const updatedSessions = [
      {
        ...sessions[0],
        step: 'completed',
      },
    ];

    rerender(
      <SessionList
        onSelectSession={vi.fn()}
        selectedTaskId={null}
        sessions={updatedSessions}
        setSessions={vi.fn()}
      />,
    );

    expect(screen.getByText('completed')).toBeInTheDocument();
  });

  it('filters sessions by search query', () => {
    const sessions = [
      {
        task_id: 'task-1',
        session_id: 'sess-1',
        name: 'odin',
        build_plan: null,
        posted_to_linear: false,
        created_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-01T00:00:00Z',
        step: 'build',
        pr_link: null,
        linear_link: null,
        research_report: null,
      },
      {
        task_id: 'task-2',
        session_id: 'sess-2',
        name: 'amon-ra',
        build_plan: null,
        posted_to_linear: false,
        created_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-01T00:00:00Z',
        step: 'completed',
        pr_link: null,
        linear_link: null,
        research_report: null,
      },
    ];

    render(
      <SessionList
        onSelectSession={vi.fn()}
        selectedTaskId={null}
        sessions={sessions}
        setSessions={vi.fn()}
      />,
    );

    expect(screen.getByText('odin')).toBeInTheDocument();
    expect(screen.getByText('amon-ra')).toBeInTheDocument();

    fireEvent.change(screen.getByPlaceholderText('Search sessions...'), {
      target: { value: 'amon' },
    });

    expect(screen.getByText('amon-ra')).toBeInTheDocument();
    expect(screen.queryByText('odin')).not.toBeInTheDocument();
  });

  it('matches project names and tags in the search query', () => {
    const sessions = [
      {
        task_id: 'task-1',
        session_id: 'sess-1',
        name: 'odin',
        build_plan: null,
        posted_to_linear: false,
        created_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-01T00:00:00Z',
        step: 'build',
        pr_link: null,
        linear_link: null,
        research_report: null,
        project_name: 'demetra',
        tags: ['Backend'],
      },
      {
        task_id: 'task-2',
        session_id: 'sess-2',
        name: 'amon-ra',
        build_plan: null,
        posted_to_linear: false,
        created_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-01T00:00:00Z',
        step: 'completed',
        pr_link: null,
        linear_link: null,
        research_report: null,
        project_name: 'ODIN',
        tags: ['Feature'],
      },
    ];

    render(
      <SessionList
        onSelectSession={vi.fn()}
        selectedTaskId={null}
        sessions={sessions}
        setSessions={vi.fn()}
      />,
    );

    fireEvent.change(screen.getByPlaceholderText('Search sessions...'), {
      target: { value: 'demetra' },
    });
    expect(screen.getByText('odin')).toBeInTheDocument();
    expect(screen.queryByText('amon-ra')).not.toBeInTheDocument();

    fireEvent.change(screen.getByPlaceholderText('Search sessions...'), {
      target: { value: 'feature' },
    });
    expect(screen.getByText('amon-ra')).toBeInTheDocument();
    expect(screen.queryByText('odin')).not.toBeInTheDocument();
  });

  it('shows empty state when no sessions match the search query', () => {
    const sessions = [
      {
        task_id: 'task-1',
        session_id: 'sess-1',
        name: 'odin',
        build_plan: null,
        posted_to_linear: false,
        created_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-01T00:00:00Z',
        step: 'build',
        pr_link: null,
        linear_link: null,
        research_report: null,
      },
    ];

    render(
      <SessionList
        onSelectSession={vi.fn()}
        selectedTaskId={null}
        sessions={sessions}
        setSessions={vi.fn()}
      />,
    );

    fireEvent.change(screen.getByPlaceholderText('Search sessions...'), {
      target: { value: 'nomatch' },
    });

    expect(screen.getByText('No matching sessions')).toBeInTheDocument();
  });

  describe('session sections', () => {
    const makeBlockSession = (
      taskId: string,
      name: string,
      step: string,
      overrides: Partial<Session> = {},
    ): Session =>
      makeSession({
        task_id: taskId,
        session_id: `sess-${taskId}`,
        name,
        step,
        ...overrides,
      });

    const renderList = (sessions: Session[]) =>
      render(
        <SessionList
          onSelectSession={vi.fn()}
          selectedTaskId={null}
          sessions={sessions}
          setSessions={vi.fn()}
        />,
      );

    it('groups sessions into active, completed, merged and backlog sections', () => {
      const { container } = renderList([
        makeBlockSession('task-done', 'completed session', 'completed'),
        makeBlockSession('task-failed', 'failed session', 'failed'),
        makeBlockSession('task-research', 'research session', 'researched', {
          created_at: daysAgo(30),
          updated_at: daysAgo(30),
        }),
        makeBlockSession('task-merged', 'merged session', 'merged', {
          created_at: daysAgo(3),
          updated_at: daysAgo(3),
        }),
        makeBlockSession('task-build', 'active session', 'build', {
          created_at: daysAgo(2),
          updated_at: daysAgo(2),
        }),
        makeBlockSession('task-stale', 'stale session', 'awaiting_input', {
          created_at: daysAgo(30),
          updated_at: daysAgo(20),
        }),
      ]);

      const list = container.querySelector('.session-list') as HTMLElement;
      expect(Array.from(list.children).map((node) => node.className)).toEqual([
        'session-section-header',
        'session-item',
        'session-section-header',
        'session-item',
        'session-item',
        'session-section-header',
        'session-item',
        'session-section-header',
        'session-item',
        'session-item',
      ]);
      expect(
        Array.from(list.querySelectorAll('.session-title')).map(
          (node) => node.textContent,
        ),
      ).toEqual([
        'active session',
        'completed session',
        'research session',
        'merged session',
        'failed session',
        'stale session',
      ]);
      expect(screen.getByText('Active')).toBeInTheDocument();
      expect(screen.getByText('Completed')).toBeInTheDocument();
      expect(screen.getByText('Merged')).toBeInTheDocument();
      expect(screen.getByText('Backlog')).toBeInTheDocument();
      expect(
        Array.from(list.querySelectorAll('.session-section-count')).map(
          (node) => node.textContent,
        ),
      ).toEqual(['1', '2', '1', '2']);
    });

    it('keeps a completed run out of the merged and backlog sections at any age', () => {
      const { container } = renderList([
        makeBlockSession('task-done', 'completed session', 'completed'),
        makeBlockSession('task-old', 'old completed session', 'completed', {
          created_at: daysAgo(90),
          updated_at: daysAgo(90),
        }),
      ]);

      expect(screen.getByText('Completed')).toBeInTheDocument();
      expect(screen.queryByText('Merged')).not.toBeInTheDocument();
      expect(screen.queryByText('Backlog')).not.toBeInTheDocument();
      expect(
        Array.from(container.querySelectorAll('.session-section-count')).map(
          (node) => node.textContent,
        ),
      ).toEqual(['0', '2']);
    });

    it('moves a merged session older than two weeks to the backlog', () => {
      const { container } = renderList([
        makeBlockSession('task-merged', 'fresh merged session', 'merged', {
          created_at: daysAgo(3),
          updated_at: daysAgo(3),
        }),
        makeBlockSession('task-old-merged', 'old merged session', 'merged', {
          created_at: daysAgo(30),
          updated_at: daysAgo(30),
        }),
      ]);

      expect(screen.getByText('Merged')).toBeInTheDocument();
      expect(screen.getByText('Backlog')).toBeInTheDocument();
      expect(screen.queryByText('Completed')).not.toBeInTheDocument();
      expect(
        Array.from(container.querySelectorAll('.session-title')).map(
          (node) => node.textContent,
        ),
      ).toEqual(['fresh merged session', 'old merged session']);
      expect(
        Array.from(container.querySelectorAll('.session-section-count')).map(
          (node) => node.textContent,
        ),
      ).toEqual(['0', '1', '1']);
    });

    it('omits the finished sections when only the active block has sessions', () => {
      const { container } = renderList([
        makeBlockSession('task-1', 'odin', 'build'),
      ]);

      expect(container.querySelectorAll('.session-section-header')).toHaveLength(1);
      expect(screen.getByText('Active')).toBeInTheDocument();
      expect(screen.queryByText('Completed')).not.toBeInTheDocument();
      expect(screen.queryByText('Merged')).not.toBeInTheDocument();
      expect(screen.queryByText('Backlog')).not.toBeInTheDocument();
      expect(screen.getByText('odin')).toBeInTheDocument();
    });

    it('shows an empty message in the active block when nothing is in progress', () => {
      const { container } = renderList([
        makeBlockSession('task-done', 'completed session', 'completed'),
      ]);

      const list = container.querySelector('.session-list') as HTMLElement;
      expect(Array.from(list.children).map((node) => node.className)).toEqual([
        'session-section-header',
        'session-section-empty',
        'session-section-header',
        'session-item',
      ]);
      expect(screen.getByText('No active sessions')).toBeInTheDocument();
      expect(screen.getByText('Completed')).toBeInTheDocument();
      expect(screen.getByText('completed session')).toBeInTheDocument();
    });

    it('keeps a recent failed session in the backlog', () => {
      const { container } = renderList([
        makeBlockSession('task-failed', 'failed session', 'failed'),
      ]);

      expect(screen.getByText('No active sessions')).toBeInTheDocument();
      expect(screen.getByText('Backlog')).toBeInTheDocument();
      expect(
        Array.from(container.querySelectorAll('.session-section-count')).map(
          (node) => node.textContent,
        ),
      ).toEqual(['0', '1']);
      expect(screen.getByText('failed session')).toBeInTheDocument();
    });

    it('keeps a live session in the active block past the staleness window', async () => {
      vi.mocked(getLiveSessionIds).mockResolvedValue(['task-live']);

      const { container } = renderList([
        makeBlockSession('task-live', 'live session', 'build', {
          created_at: daysAgo(30),
          updated_at: daysAgo(30),
        }),
      ]);

      await waitFor(() =>
        expect(container.querySelector('.session-item.live')).toBeInTheDocument(),
      );
      expect(screen.getByText('Active')).toBeInTheDocument();
      expect(container.querySelector('.session-section-count')?.textContent).toBe('1');
      expect(screen.queryByText('Backlog')).not.toBeInTheDocument();
    });

    it('splits the filtered sessions, so a search that hides every completed session drops the header', () => {
      renderList([
        makeBlockSession('task-active', 'odin', 'build', {
          updated_at: daysAgo(1),
        }),
        makeBlockSession('task-done', 'amon-ra', 'completed'),
      ]);

      expect(screen.getByText('Completed')).toBeInTheDocument();

      fireEvent.change(screen.getByPlaceholderText('Search sessions...'), {
        target: { value: 'odin' },
      });

      expect(screen.queryByText('Completed')).not.toBeInTheDocument();
      expect(screen.getByText('odin')).toBeInTheDocument();
      expect(screen.queryByText('amon-ra')).not.toBeInTheDocument();
    });

    it('re-polls the live status on the 5s interval', async () => {
      const intervalSpy = vi.spyOn(globalThis, 'setInterval');

      renderList([makeBlockSession('task-1', 'odin', 'build')]);
      await waitFor(() => expect(getLiveSessionIds).toHaveBeenCalled());

      const poll = intervalSpy.mock.calls.find(([, delay]) => delay === 5000)?.[0] as () => Promise<void>;
      vi.mocked(getLiveSessionIds).mockClear();
      await act(async () => {
        await poll();
      });

      expect(getLiveSessionIds).toHaveBeenCalledTimes(1);
      intervalSpy.mockRestore();
    });

    it('marks the sessions a running job reports as live', async () => {
      vi.mocked(getLiveSessionIds).mockResolvedValue(['task-live']);

      renderList([
        makeBlockSession('task-live', 'live session', 'build'),
        makeBlockSession('task-idle', 'idle session', 'review'),
      ]);

      const liveItem = screen
        .getByText('live session')
        .closest('.session-item') as HTMLElement;
      await waitFor(() => expect(liveItem).toHaveClass('live'));
      expect(screen.getByText('build')).toHaveAttribute(
        'title',
        'Live — running',
      );
      expect(
        screen.getByText('idle session').closest('.session-item') as HTMLElement,
      ).not.toHaveClass('live');
    });

    it('drops the live flag when the live poll fails', async () => {
      vi.mocked(getLiveSessionIds).mockRejectedValue(new Error('broker down'));

      const { container } = renderList([makeBlockSession('task-1', 'odin', 'build')]);

      await waitFor(() => expect(getLiveSessionIds).toHaveBeenCalled());
      expect(container.querySelector('.session-item.live')).toBeNull();
      expect(screen.getByText('odin')).toBeInTheDocument();
    });

    it('ignores a stale live poll that resolves after a newer one', async () => {
      const intervalSpy = vi.spyOn(globalThis, 'setInterval');
      vi.mocked(getLiveSessionIds).mockResolvedValue(['task-live']);

      const { container } = renderList([
        makeBlockSession('task-live', 'odin', 'build'),
      ]);
      await waitFor(() =>
        expect(
          container.querySelector('.session-item.live'),
        ).toBeInTheDocument(),
      );

      const poll = intervalSpy.mock.calls.find(
        ([, delay]) => delay === 5000,
      )?.[0] as () => Promise<void>;
      let resolveStale: (taskIds: string[]) => void = () => {};
      const stale = new Promise<string[]>((resolve) => {
        resolveStale = resolve;
      });
      vi.mocked(getLiveSessionIds).mockReset();
      vi.mocked(getLiveSessionIds)
        .mockReturnValueOnce(stale)
        .mockResolvedValueOnce([]);

      await act(async () => {
        const stalePoll = poll();
        const newerPoll = poll();
        await newerPoll;
        resolveStale(['task-live']);
        await stalePoll;
      });

      expect(container.querySelector('.session-item.live')).toBeNull();
      intervalSpy.mockRestore();
    });

    it('keeps the newest live result when a stale poll fails', async () => {
      const intervalSpy = vi.spyOn(globalThis, 'setInterval');

      const { container } = renderList([
        makeBlockSession('task-live', 'odin', 'build'),
      ]);
      await waitFor(() => expect(getLiveSessionIds).toHaveBeenCalled());

      const poll = intervalSpy.mock.calls.find(
        ([, delay]) => delay === 5000,
      )?.[0] as () => Promise<void>;
      let rejectStale: (error: Error) => void = () => {};
      const stale = new Promise<string[]>((_, reject) => {
        rejectStale = reject;
      });
      vi.mocked(getLiveSessionIds).mockReset();
      vi.mocked(getLiveSessionIds)
        .mockReturnValueOnce(stale)
        .mockResolvedValueOnce(['task-live']);

      await act(async () => {
        const stalePoll = poll();
        const newerPoll = poll();
        await newerPoll;
        rejectStale(new Error('broker down'));
        await stalePoll;
      });

      expect(
        container.querySelector('.session-item.live'),
      ).toBeInTheDocument();
      intervalSpy.mockRestore();
    });
  });
});
