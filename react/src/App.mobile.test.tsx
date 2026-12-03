import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, within } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import App from './App';
import { getCurrentUser, getLiveSessionIds, getSessions } from './services/api';
import type { Session } from './services/api';

vi.mock('./services/api', () => ({
  getCurrentUser: vi.fn(),
  logout: vi.fn().mockResolvedValue(undefined),
  login: vi.fn(),
  signup: vi.fn(),
  loginWithPassword: vi.fn(),
  isWaitlistedError: vi.fn(),
  deleteSession: vi.fn().mockResolvedValue(undefined),
  getSessions: vi.fn(),
  getLiveSessionIds: vi.fn(),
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
}));

vi.mock('./components/LogConsole', () => ({
  LogConsole: () => <div data-testid="log-console" />,
  default: () => <div data-testid="log-console" />,
}));

vi.mock('./components/ChatPanel', () => ({
  ChatPanel: () => <div data-testid="chat-panel" />,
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
};

const viewContainer = () => document.querySelector('.main-content-body') as HTMLElement;

describe('App mobile navigation', () => {
  beforeEach(() => {
    localStorage.setItem('user', JSON.stringify(user));
    vi.mocked(getCurrentUser).mockResolvedValue(user);
    vi.mocked(getSessions).mockResolvedValue([session]);
    vi.mocked(getLiveSessionIds).mockResolvedValue([]);
  });

  afterEach(() => {
    localStorage.clear();
    vi.clearAllMocks();
  });

  it('opens the session log when a session is selected and returns to the list', async () => {
    render(<App />);

    expect(viewContainer()).toHaveClass('show-sessions');

    fireEvent.click(await screen.findByText('Test Session'));

    expect(viewContainer()).toHaveClass('show-console');
    expect(await screen.findByTestId('log-console')).toBeInTheDocument();
    expect(document.querySelector('.console-container')?.firstElementChild).toHaveClass('console-toolbar');

    fireEvent.click(screen.getByLabelText('Back to sessions'));

    expect(viewContainer()).toHaveClass('show-sessions');
  });

  it('navigates between the list and the log from the top-right menu', async () => {
    render(<App />);

    await screen.findByText('Test Session');
    expect(viewContainer()).toHaveClass('show-sessions');

    fireEvent.click(screen.getByLabelText('Menu'));
    fireEvent.click(within(document.querySelector('.burger-menu') as HTMLElement).getByText('Session log'));

    expect(viewContainer()).toHaveClass('show-console');

    fireEvent.click(screen.getByLabelText('Menu'));
    fireEvent.click(within(document.querySelector('.burger-menu') as HTMLElement).getByText('Sessions'));

    expect(viewContainer()).toHaveClass('show-sessions');
  });

  it('shows the session search instead of a global search trigger', async () => {
    render(<App />);

    await screen.findByText('Test Session');

    expect(screen.getByPlaceholderText('Search sessions...')).toBeInTheDocument();
    expect(screen.queryByLabelText('Open command palette')).not.toBeInTheDocument();
  });

  it('keeps the list on screen when a session is selected automatically', async () => {
    render(<App />);

    await screen.findByText('Test Session');

    expect(viewContainer()).toHaveClass('show-sessions');
  });
});
