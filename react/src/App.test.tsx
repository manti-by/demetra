import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import App from './App';
import { getCurrentUser, getSessions } from './services/api';
import type { Session } from './services/api';

vi.mock('./services/api', () => ({
  getCurrentUser: vi.fn(),
  login: vi.fn(),
  signup: vi.fn(),
  loginWithPassword: vi.fn(),
  logout: vi.fn().mockResolvedValue(undefined),
  isWaitlistedError: vi.fn(),
  deleteSession: vi.fn().mockResolvedValue(undefined),
  getSessions: vi.fn(),
  getLiveSessionIds: vi.fn().mockResolvedValue([]),
  getAppInfo: vi.fn().mockResolvedValue(null),
  getProjects: vi.fn().mockResolvedValue([]),
  createProject: vi.fn(),
  deleteProject: vi.fn(),
  getProjectEnvironment: vi.fn().mockResolvedValue([]),
  upsertProjectEnvironment: vi.fn(),
  deleteProjectEnvironment: vi.fn(),
  getUserEnvironment: vi.fn().mockResolvedValue([]),
  upsertUserEnvironment: vi.fn(),
  deleteUserEnvironment: vi.fn(),
  getChat: vi.fn(),
  rerunChat: vi.fn(),
  postChatMessage: vi.fn(),
}));

const logConsoleProbe = vi.hoisted(() => ({
  renderCount: 0,
  activeSteps: undefined as string[] | null | undefined,
  labels: undefined as string[] | null | undefined,
}));

vi.mock('./components/LogConsole', () => {
  const status = {
    step: 'build',
    name: 'Test Session',
    is_research: false,
    feedback_loops: { review: 0, test: 0 },
    active_steps: ['build', 'tests'],
  };
  const LogConsole = (props: {
    activeSteps?: string[] | null;
    labels?: string[] | null;
    onSessionStatus?: (taskId: string, data: typeof status) => void;
  }) => {
    logConsoleProbe.renderCount += 1;
    logConsoleProbe.activeSteps = props.activeSteps;
    logConsoleProbe.labels = props.labels;
    return (
      <div data-testid="log-console">
        <span data-testid="active-steps">
          {JSON.stringify(props.activeSteps ?? null)}
        </span>
        <button
          type="button"
          data-testid="status-change"
          onClick={() => props.onSessionStatus?.('task-1', status)}
        />
        <button
          type="button"
          data-testid="status-same"
          onClick={() => props.onSessionStatus?.('task-1', status)}
        />
      </div>
    );
  };
  return { LogConsole, default: LogConsole };
});

vi.mock('./components/ChatPanel', () => ({
  ChatPanel: () => <div data-testid="chat-panel" />,
  default: () => <div data-testid="chat-panel" />,
}));

vi.mock('./components/SessionArtifacts', () => ({
  SessionArtifacts: () => null,
}));

const user = { id: 'user-1', github_username: 'tester', email: 'tester@example.com' };

const session: Session = {
  task_id: 'task-1',
  session_id: 'sess-1',
  name: 'Test Session',
  build_plan: null,
  posted_to_linear: false,
  created_at: new Date().toISOString(),
  updated_at: new Date().toISOString(),
  step: 'build',
  pr_link: null,
  linear_link: null,
  research_report: null,
  active_steps: null,
};

describe('App', () => {
  beforeEach(() => {
    logConsoleProbe.renderCount = 0;
    logConsoleProbe.activeSteps = undefined;
    logConsoleProbe.labels = undefined;
    localStorage.setItem('user', JSON.stringify(user));
    vi.mocked(getCurrentUser).mockResolvedValue(user);
    vi.mocked(getSessions).mockResolvedValue([session]);
  });

  afterEach(() => {
    localStorage.clear();
    vi.clearAllMocks();
  });

  it('renders without crashing', () => {
    render(<App />);
  });

  it('replaces the stored session when only the active agents change', async () => {
    render(<App />);

    const activeSteps = await screen.findByTestId('active-steps');
    expect(activeSteps).toHaveTextContent('null');

    fireEvent.click(screen.getByTestId('status-change'));

    await waitFor(() => {
      expect(screen.getByTestId('active-steps')).toHaveTextContent(
        '["build","tests"]',
      );
    });
  });

  it('keeps the previous session when a fully identical status arrives', async () => {
    render(<App />);

    await screen.findByTestId('active-steps');
    fireEvent.click(screen.getByTestId('status-change'));
    await waitFor(() => {
      expect(screen.getByTestId('active-steps')).toHaveTextContent(
        '["build","tests"]',
      );
    });

    const rendersAfterChange = logConsoleProbe.renderCount;
    fireEvent.click(screen.getByTestId('status-same'));

    expect(logConsoleProbe.renderCount).toBe(rendersAfterChange);
  });

  it('passes the FastTrack label of the selected session to the diagram', async () => {
    vi.mocked(getSessions).mockResolvedValue([{ ...session, labels: ['FastTrack'] }]);

    render(<App />);

    await screen.findByTestId('log-console');
    await waitFor(() => {
      expect(logConsoleProbe.labels).toEqual(['FastTrack']);
    });
  });

  it('passes the FullFlow label of the selected session to the diagram', async () => {
    vi.mocked(getSessions).mockResolvedValue([{ ...session, labels: ['FullFlow'] }]);

    render(<App />);

    await screen.findByTestId('log-console');
    await waitFor(() => {
      expect(logConsoleProbe.labels).toEqual(['FullFlow']);
    });
  });
});
