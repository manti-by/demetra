import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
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

interface SectionView {
  title: string;
  header: HTMLElement;
  count: string;
  items: string[];
}

function sectionTitle(header: HTMLElement): string {
  const count = header.querySelector('.session-section-count')?.textContent ?? '';
  return (header.textContent ?? '').replace(count, '').trim();
}

function readSections(container: HTMLElement): SectionView[] {
  const list = container.querySelector('.session-list');
  if (!list) return [];
  const sections: SectionView[] = [];
  for (const child of Array.from(list.children)) {
    if (child.classList.contains('session-section-header')) {
      sections.push({
        title: sectionTitle(child as HTMLElement),
        header: child as HTMLElement,
        count: child.querySelector('.session-section-count')?.textContent ?? '',
        items: [],
      });
    } else if (child.classList.contains('session-item')) {
      const title = child.querySelector('.session-title')?.textContent ?? '';
      sections[sections.length - 1]?.items.push(title);
    }
  }
  return sections;
}

function headerFor(container: HTMLElement, title: string): HTMLElement {
  const node = Array.from(
    container.querySelectorAll<HTMLElement>('.session-section-header'),
  ).find((candidate) => sectionTitle(candidate) === title);
  if (!node) throw new Error(`No section header for ${title}`);
  return node;
}

function expandAllSections(container: HTMLElement): void {
  for (const header of Array.from(
    container.querySelectorAll<HTMLElement>('.session-section-header'),
  )) {
    if (header.getAttribute('aria-expanded') === 'false') fireEvent.click(header);
  }
}

function sectionItems(container: HTMLElement, title: string): string[] {
  return (
    readSections(container).find((section) => section.title === title)?.items ?? []
  );
}

describe('SessionList', () => {
  beforeEach(() => {
    localStorage.clear();
    vi.mocked(getSessions).mockReset();
    vi.mocked(getSessions).mockResolvedValue([]);
    vi.mocked(getLiveSessionIds).mockReset();
    vi.mocked(getLiveSessionIds).mockResolvedValue([]);
  });

  afterEach(() => {
    vi.restoreAllMocks();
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

    const { container } = render(
      <SessionList
        onSelectSession={vi.fn()}
        selectedTaskId={null}
        sessions={sessions}
        setSessions={vi.fn()}
      />,
    );
    expandAllSections(container);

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

    const { container } = render(
      <SessionList
        onSelectSession={vi.fn()}
        selectedTaskId={null}
        sessions={sessions}
        setSessions={vi.fn()}
      />,
    );
    expandAllSections(container);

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

    const { container } = render(
      <SessionList
        onSelectSession={vi.fn()}
        selectedTaskId={null}
        sessions={sessions}
        setSessions={vi.fn()}
      />,
    );
    expandAllSections(container);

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

    const { container, rerender } = render(
      <SessionList
        onSelectSession={vi.fn()}
        selectedTaskId={null}
        sessions={sessions}
        setSessions={vi.fn()}
      />,
    );
    expandAllSections(container);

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

    const { container } = render(
      <SessionList
        onSelectSession={vi.fn()}
        selectedTaskId={null}
        sessions={sessions}
        setSessions={vi.fn()}
      />,
    );
    expandAllSections(container);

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

    const { container } = render(
      <SessionList
        onSelectSession={vi.fn()}
        selectedTaskId={null}
        sessions={sessions}
        setSessions={vi.fn()}
      />,
    );
    expandAllSections(container);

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

  describe('sections', () => {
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

    const allBuckets = (): Session[] => [
      makeBlockSession('task-active', 'active session', 'build', {
        created_at: daysAgo(1),
        updated_at: daysAgo(1),
      }),
      makeBlockSession('task-stale', 'stale session', 'build', {
        created_at: daysAgo(30),
        updated_at: daysAgo(30),
      }),
      makeBlockSession('task-done', 'completed session', 'completed', {
        created_at: daysAgo(1),
        updated_at: daysAgo(1),
      }),
      makeBlockSession('task-research', 'research session', 'researched', {
        created_at: daysAgo(1),
        updated_at: daysAgo(1),
      }),
      makeBlockSession('task-merged', 'merged session', 'merged', {
        created_at: daysAgo(1),
        updated_at: daysAgo(1),
      }),
      makeBlockSession('task-old-merged', 'old merged session', 'merged', {
        created_at: daysAgo(30),
        updated_at: daysAgo(30),
      }),
      makeBlockSession('task-failed', 'failed session', 'failed', {
        created_at: daysAgo(1),
        updated_at: daysAgo(1),
      }),
    ];

    it('renders four section headers in order with their counts', () => {
      const { container } = renderList(allBuckets());

      const sections = readSections(container);
      expect(sections.map((section) => section.title)).toEqual([
        'Active',
        'Completed',
        'Merged',
        'Backlog',
      ]);
      expect(container.querySelectorAll('.session-section-header')).toHaveLength(4);
      expect(sections.map((section) => section.count)).toEqual(['1', '2', '1', '3']);
    });

    it('groups sessions into Active, Completed, Merged and Backlog', () => {
      const { container } = renderList(allBuckets());
      expandAllSections(container);

      const sections = readSections(container);
      const titles = Object.fromEntries(
        sections.map((section) => [section.title, section.items]),
      ) as Record<string, string[]>;
      expect(titles.Active).toEqual(['active session']);
      expect(titles.Completed).toEqual(['completed session', 'research session']);
      expect(titles.Merged).toEqual(['merged session']);
      expect(titles.Backlog).toEqual([
        'stale session',
        'old merged session',
        'failed session',
      ]);
    });

    it('measures the two-week staleness window from updated_at', () => {
      const { container } = renderList([
        makeBlockSession('task-updated', 'recently updated', 'build', {
          created_at: daysAgo(60),
          updated_at: daysAgo(1),
        }),
        makeBlockSession('task-untouched', 'long untouched', 'build', {
          created_at: daysAgo(1),
          updated_at: daysAgo(30),
        }),
      ]);
      expandAllSections(container);

      expect(sectionItems(container, 'Active')).toEqual(['recently updated']);
      expect(sectionItems(container, 'Backlog')).toEqual(['long untouched']);
    });

    it('keeps a live session in Active past the staleness window', async () => {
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
      expect(sectionItems(container, 'Active')).toEqual(['live session']);
      expect(sectionItems(container, 'Backlog')).toEqual([]);
      expect(
        readSections(container).find((section) => section.title === 'Backlog')
          ?.count,
      ).toBe('0');
    });

    it('toggles each section open and closed from its header', () => {
      const { container } = renderList([
        makeBlockSession('task-active', 'active session', 'build'),
        makeBlockSession('task-done', 'completed session', 'completed'),
      ]);

      const active = headerFor(container, 'Active');
      expect(active).toHaveAttribute('aria-expanded', 'true');
      fireEvent.click(active);
      expect(active).toHaveAttribute('aria-expanded', 'false');
      expect(screen.queryByText('active session')).not.toBeInTheDocument();
      expect(within(active).getByText('1')).toBeInTheDocument();
      fireEvent.click(active);
      expect(active).toHaveAttribute('aria-expanded', 'true');
      expect(screen.getByText('active session')).toBeInTheDocument();

      const completed = headerFor(container, 'Completed');
      expect(completed).toHaveAttribute('aria-expanded', 'false');
      fireEvent.click(completed);
      expect(completed).toHaveAttribute('aria-expanded', 'true');
      expect(screen.getByText('completed session')).toBeInTheDocument();
      fireEvent.click(completed);
      expect(completed).toHaveAttribute('aria-expanded', 'false');
      expect(screen.queryByText('completed session')).not.toBeInTheDocument();
      expect(within(completed).getByText('1')).toBeInTheDocument();
    });

    it('starts with only the Active section expanded', () => {
      const { container } = renderList(allBuckets());

      const sections = readSections(container);
      expect(
        sections
          .filter(
            (section) => section.header.getAttribute('aria-expanded') === 'true',
          )
          .map((section) => section.title),
      ).toEqual(['Active']);
      expect(sectionItems(container, 'Active')).toEqual(['active session']);
      expect(sectionItems(container, 'Completed')).toEqual([]);
      expect(sectionItems(container, 'Merged')).toEqual([]);
      expect(sectionItems(container, 'Backlog')).toEqual([]);
      expect(container.querySelectorAll('.session-item')).toHaveLength(1);
    });

    it('restores the collapsed state after a remount', () => {
      const sessions = allBuckets();
      const first = renderList(sessions);
      fireEvent.click(headerFor(first.container, 'Active'));
      fireEvent.click(headerFor(first.container, 'Backlog'));
      first.unmount();

      const second = renderList(sessions);
      expect(headerFor(second.container, 'Active')).toHaveAttribute(
        'aria-expanded',
        'false',
      );
      expect(sectionItems(second.container, 'Active')).toEqual([]);
      expect(headerFor(second.container, 'Backlog')).toHaveAttribute(
        'aria-expanded',
        'true',
      );
      expect(sectionItems(second.container, 'Backlog')).toEqual([
        'stale session',
        'old merged session',
        'failed session',
      ]);
    });

    it('prefers a stored section state over the defaults', () => {
      const sessions = [
        makeBlockSession('task-active', 'active session', 'build'),
        makeBlockSession('task-done', 'completed session', 'completed'),
      ];
      const first = renderList(sessions);
      fireEvent.click(headerFor(first.container, 'Active'));
      fireEvent.click(headerFor(first.container, 'Completed'));
      first.unmount();

      const second = renderList(sessions);
      expect(sectionItems(second.container, 'Active')).toEqual([]);
      expect(sectionItems(second.container, 'Completed')).toEqual([
        'completed session',
      ]);
    });

    it('falls back to the defaults when storage is unavailable', () => {
      const getItem = vi
        .spyOn(Storage.prototype, 'getItem')
        .mockImplementation(() => {
          throw new Error('storage blocked');
        });
      const setItem = vi
        .spyOn(Storage.prototype, 'setItem')
        .mockImplementation(() => {
          throw new Error('storage blocked');
        });
      try {
        const { container } = renderList([
          makeBlockSession('task-active', 'active session', 'build'),
          makeBlockSession('task-done', 'completed session', 'completed'),
        ]);

        expect(screen.getByText('active session')).toBeInTheDocument();
        expect(sectionItems(container, 'Completed')).toEqual([]);

        fireEvent.click(headerFor(container, 'Completed'));
        expect(screen.getByText('completed session')).toBeInTheDocument();
      } finally {
        getItem.mockRestore();
        setItem.mockRestore();
      }
    });

    it('filters sessions within their sections', () => {
      const { container } = renderList([
        makeBlockSession('task-odin', 'odin', 'build'),
        makeBlockSession('task-amon', 'amon-ra', 'completed'),
      ]);

      fireEvent.change(screen.getByPlaceholderText('Search sessions...'), {
        target: { value: 'odin' },
      });

      expect(screen.getByText('odin')).toBeInTheDocument();
      expect(screen.queryByText('amon-ra')).not.toBeInTheDocument();
      expect(sectionItems(container, 'Active')).toEqual(['odin']);
      const completed = readSections(container).find(
        (section) => section.title === 'Completed',
      );
      if (completed) expect(completed.count).toBe('0');
    });

    it('shows the active empty message while nothing is in progress', () => {
      const { container } = renderList([
        makeBlockSession('task-done', 'completed session', 'completed'),
      ]);

      expect(screen.getByText('No active sessions')).toBeInTheDocument();
      expect(headerFor(container, 'Completed')).toHaveAttribute(
        'aria-expanded',
        'false',
      );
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
