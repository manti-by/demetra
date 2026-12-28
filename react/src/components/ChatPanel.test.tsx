import { beforeEach, describe, it, expect, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { ChatPanel } from './ChatPanel';
import {
  getChat,
  postChatMessage,
  postQuestionAnswer,
  rerunChat,
  runChat,
  updateChat,
  type ChatDetail,
  type ChatMessage,
  type ChatMessageKind,
} from '../services/api';

vi.mock(new URL('../services/api.ts', import.meta.url).pathname, () => ({
  getChat: vi.fn(),
  postChatMessage: vi.fn(),
  postQuestionAnswer: vi.fn(),
  rerunChat: vi.fn(),
  runChat: vi.fn(),
  updateChat: vi.fn(),
}));

function makeDetail(overrides: Partial<ChatDetail> = {}): ChatDetail {
  return {
    chat: {
      id: 'CH-1',
      chat_id: 1,
      identifier: 'CH-1',
      title: 'Add authentication',
      description: 'Wire up login',
      priority: 0,
      state: 'build',
      url: null,
      user_id: 'u1',
      project_id: 'p1',
      project_name: 'demetra',
      tags: ['Backend'],
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
      kind: 'chat',
    },
    messages: [
      {
        id: 'm1',
        task_id: 'CH-1',
        parent_id: null,
        related_id: null,
        source: 'chat',
        external_id: null,
        body: 'Started working on it',
        created_at: '2026-01-01T00:00:00Z',
        author_id: null,
        author_name: null,
        is_system: true,
        is_added_to_context: false,
        kind: 'status',
      },
    ],
    session: { step: 'build', name: 'Add authentication', is_research: false, is_chat: true },
    ...overrides,
  };
}

function makeMessage(overrides: Partial<ChatMessage> = {}): ChatMessage {
  return {
    id: 'm-md',
    task_id: 'CH-1',
    parent_id: null,
    related_id: null,
    source: 'chat',
    external_id: null,
    body: '## Heading\n\nSome **bold** text',
    created_at: '2026-01-01T00:00:00Z',
    author_id: null,
    author_name: null,
    is_system: true,
    is_added_to_context: false,
    kind: 'message',
    ...overrides,
  };
}

function draftDetail(): ChatDetail {
  return makeDetail({
    session: { step: 'draft', name: 'Add authentication', is_research: false, is_chat: true },
  });
}

describe('ChatPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders the chat title with its task id and messages', async () => {
    vi.mocked(getChat).mockResolvedValue(makeDetail());

    render(<ChatPanel taskId="CH-1" />);

    await waitFor(() => {
      expect(screen.getByText('CH-1: Add authentication')).toBeInTheDocument();
    });
    expect(screen.getByText('Started working on it')).toBeInTheDocument();
  });

  it('renders a single session state flow inside the panel', async () => {
    vi.mocked(getChat).mockResolvedValue(makeDetail());

    const { container } = render(<ChatPanel taskId="CH-1" showLogs={false} />);

    await waitFor(() => {
      expect(container.querySelector('.session-flow')).not.toBeNull();
    });
    expect(container.querySelectorAll('.session-flow')).toHaveLength(1);
  });

  it('shows both concurrently active agents from the chat session detail', async () => {
    vi.mocked(getChat).mockResolvedValue(
      makeDetail({
        session: {
          step: 'build',
          name: 'Add authentication',
          is_research: false,
          is_chat: true,
          active_steps: ['build', 'tests'],
        },
      }),
    );

    const { container } = render(<ChatPanel taskId="CH-1" showLogs={false} />);

    await waitFor(() => {
      expect(container.querySelector('[data-node="build"]')).toHaveAttribute(
        'data-state',
        'active',
      );
    });
    expect(container.querySelector('[data-node="tests"]')).toHaveAttribute(
      'data-state',
      'active',
    );
  });

  it('draws the simple chain for a FastTrack chat session', async () => {
    vi.mocked(getChat).mockResolvedValue(
      makeDetail({
        session: {
          step: 'build',
          name: 'Add authentication',
          is_research: false,
          is_chat: true,
          labels: ['FastTrack'],
        },
      }),
    );

    const { container } = render(<ChatPanel taskId="CH-1" showLogs={false} />);

    await waitFor(() => {
      expect(container.querySelector('[data-node="plan"]')).not.toBeNull();
    });
    expect(container.querySelector('[data-node="test-plan"]')).toBeNull();
    expect(container.querySelector('[data-node="tests"]')).toBeNull();
    expect(container.querySelector('[data-node="merged"]')).toBeNull();
  });

  it('draws the complex chain for a FullFlow chat session', async () => {
    vi.mocked(getChat).mockResolvedValue(
      makeDetail({
        session: {
          step: 'build',
          name: 'Add authentication',
          is_research: false,
          is_chat: true,
          labels: ['FullFlow'],
        },
      }),
    );

    const { container } = render(<ChatPanel taskId="CH-1" showLogs={false} />);

    await waitFor(() => {
      expect(container.querySelector('[data-node="test-plan"]')).not.toBeNull();
    });
    expect(container.querySelector('[data-node="tests"]')).not.toBeNull();
    expect(container.querySelector('[data-node="merged"]')).not.toBeNull();
  });

  it('shows the logs toggle only when a handler is provided', async () => {
    vi.mocked(getChat).mockResolvedValue(makeDetail());

    const { rerender } = render(<ChatPanel taskId="CH-1" />);
    await waitFor(() => {
      expect(screen.getByText('CH-1: Add authentication')).toBeInTheDocument();
    });
    expect(screen.queryByText('Show logs')).not.toBeInTheDocument();

    rerender(<ChatPanel taskId="CH-1" onShowLogsToggle={vi.fn()} />);
    expect(screen.getByText('Show logs')).toBeInTheDocument();
  });

  it('shows the delete button only when a handler is provided', async () => {
    vi.mocked(getChat).mockResolvedValue(makeDetail());

    const { rerender } = render(<ChatPanel taskId="CH-1" />);
    await waitFor(() => {
      expect(screen.getByText('CH-1: Add authentication')).toBeInTheDocument();
    });
    expect(screen.queryByText('Delete')).not.toBeInTheDocument();

    rerender(<ChatPanel taskId="CH-1" onDeleteSession={vi.fn()} />);
    expect(screen.getByText('Delete')).toBeInTheDocument();
  });

  it('deletes the session with its task id', async () => {
    vi.mocked(getChat).mockResolvedValue(makeDetail());
    const onDeleteSession = vi.fn();

    render(<ChatPanel taskId="CH-1" onDeleteSession={onDeleteSession} />);

    fireEvent.click(await screen.findByText('Delete'));

    expect(onDeleteSession).toHaveBeenCalledWith('CH-1');
  });

  it('ignores repeated delete clicks for the same task while a request is in flight', async () => {
    vi.mocked(getChat).mockResolvedValue(makeDetail());
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const onDeleteSession = vi.fn().mockReturnValue(gate);

    render(<ChatPanel taskId="CH-1" onDeleteSession={onDeleteSession} />);

    fireEvent.click(await screen.findByText('Delete'));
    fireEvent.click(screen.getByText('Delete'));

    expect(onDeleteSession).toHaveBeenCalledTimes(1);

    await act(async () => {
      release();
      await gate;
    });
  });

  it('allows a new delete request after the previous one settles', async () => {
    vi.mocked(getChat).mockResolvedValue(makeDetail());
    const onDeleteSession = vi.fn().mockResolvedValue(undefined);

    render(<ChatPanel taskId="CH-1" onDeleteSession={onDeleteSession} />);

    fireEvent.click(await screen.findByText('Delete'));
    await act(async () => {
      await Promise.resolve();
    });
    fireEvent.click(screen.getByText('Delete'));
    await act(async () => {
      await Promise.resolve();
    });

    expect(onDeleteSession).toHaveBeenCalledTimes(2);
  });

  it('does not render a free-form reply composer for a chat workflow', async () => {
    vi.mocked(getChat).mockResolvedValue(makeDetail());

    const { container } = render(<ChatPanel taskId="CH-1" />);

    await screen.findByText('CH-1: Add authentication');
    expect(
      screen.queryByPlaceholderText('Reply to the workflow...'),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('Send')).not.toBeInTheDocument();
    expect(container.querySelector('.chat-composer')).toBeNull();
    expect(container.querySelectorAll('textarea')).toHaveLength(0);
  });

  it('offers no button that posts a free-form message', async () => {
    vi.mocked(getChat).mockResolvedValue(makeDetail());

    render(<ChatPanel taskId="CH-1" />);

    await screen.findByText('CH-1: Add authentication');
    expect(
      screen.queryByRole('button', { name: 'Send' }),
    ).not.toBeInTheDocument();
    expect(postChatMessage).not.toHaveBeenCalled();
  });

  it('labels the chat state chart setup node Setup', async () => {
    vi.mocked(getChat).mockResolvedValue(makeDetail());

    const { container } = render(<ChatPanel taskId="CH-1" />);

    await screen.findByText('CH-1: Add authentication');
    expect(container.querySelector('[data-node="linear"]')).toHaveTextContent(
      'Setup',
    );
    expect(screen.queryByText('Linear')).not.toBeInTheDocument();
  });

  it('keeps the per-question answer form without the reply composer', async () => {
    vi.mocked(getChat).mockResolvedValue(
      makeDetail({
        messages: [
          makeMessage({ id: 'q1', kind: 'question', body: '## Question:\nWhich database?' }),
        ],
      }),
    );
    vi.mocked(postQuestionAnswer).mockResolvedValue({
      message: makeMessage({ id: 'a1', kind: 'answer', body: 'Postgres', related_id: 'q1' }),
    });

    const { container } = render(<ChatPanel taskId="CH-1" />);

    const input = await screen.findByPlaceholderText('Your answer...');
    fireEvent.change(input, { target: { value: 'Postgres' } });
    fireEvent.click(screen.getByText('Answer'));

    await waitFor(() => {
      expect(postQuestionAnswer).toHaveBeenCalledWith('CH-1', 'q1', 'Postgres');
    });
    expect(container.querySelector('.chat-composer')).toBeNull();
    expect(
      screen.queryByPlaceholderText('Reply to the workflow...'),
    ).not.toBeInTheDocument();
  });

  it('shows the description as read-only text', async () => {
    vi.mocked(getChat).mockResolvedValue(makeDetail());

    render(<ChatPanel taskId="CH-1" />);

    expect(await screen.findByText('Wire up login')).toBeInTheDocument();
    expect(screen.queryByDisplayValue('Wire up login')).not.toBeInTheDocument();
  });

  it('renders the description as markdown', async () => {
    const detail = makeDetail();
    detail.chat = { ...detail.chat, description: 'Wire up **login**' };
    vi.mocked(getChat).mockResolvedValue(detail);

    const { container } = render(<ChatPanel taskId="CH-1" />);

    await screen.findByText('CH-1: Add authentication');
    expect(container.querySelector('.chat-description-text strong')).toHaveTextContent('login');
    expect(screen.queryByText('Wire up **login**')).not.toBeInTheDocument();
  });

  it.each<ChatMessageKind>(['plan', 'question', 'research', 'message'])(
    'renders %s messages as markdown',
    async (kind) => {
      vi.mocked(getChat).mockResolvedValue(
        makeDetail({ messages: [makeMessage({ kind })] }),
      );

      const { container } = render(<ChatPanel taskId="CH-1" />);

      await screen.findByText('CH-1: Add authentication');
      expect(container.querySelector('.chat-message-body h2')).toHaveTextContent('Heading');
      expect(container.querySelector('.chat-message-body strong')).toHaveTextContent('bold');
    },
  );

  it('omits the kind label on question messages', async () => {
    vi.mocked(getChat).mockResolvedValue(
      makeDetail({
        messages: [makeMessage({ kind: 'question', body: '## Question:\nWhich database?' })],
      }),
    );

    const { container } = render(<ChatPanel taskId="CH-1" />);

    await screen.findByText('CH-1: Add authentication');
    expect(container.querySelector('.chat-message-kind')).toBeNull();
  });

  it('keeps the kind label on other messages', async () => {
    vi.mocked(getChat).mockResolvedValue(
      makeDetail({ messages: [makeMessage({ kind: 'plan' })] }),
    );

    const { container } = render(<ChatPanel taskId="CH-1" />);

    await screen.findByText('CH-1: Add authentication');
    expect(container.querySelector('.chat-message-kind')).toHaveTextContent('Build plan');
  });

  it('keeps failure messages as plain text', async () => {
    vi.mocked(getChat).mockResolvedValue(
      makeDetail({
        messages: [
          makeMessage({
            kind: 'failure',
            body: '## Build failed\n\nSome **bold** detail',
          }),
        ],
      }),
    );

    const { container } = render(<ChatPanel taskId="CH-1" />);

    await screen.findByText('CH-1: Add authentication');
    expect(screen.getByText('Some **bold** detail')).toBeInTheDocument();
    expect(container.querySelector('.chat-message-body strong')).toBeNull();
    expect(container.querySelector('.chat-message-body h2')).toBeNull();
  });

  it('keeps status messages as plain text', async () => {
    vi.mocked(getChat).mockResolvedValue(
      makeDetail({ messages: [makeMessage({ kind: 'status', body: 'Working on **it**' })] }),
    );

    render(<ChatPanel taskId="CH-1" />);

    expect(await screen.findByText('Working on **it**')).toBeInTheDocument();
  });

  it('offers re-run for a failed session', async () => {
    vi.mocked(getChat).mockResolvedValue(
      makeDetail({
        session: { step: 'failed', name: 'Add authentication', is_research: false, is_chat: true },
      }),
    );

    render(<ChatPanel taskId="CH-1" />);

    await waitFor(() => {
      expect(screen.getByText('Re-run')).toBeInTheDocument();
    });
  });

  it('does not offer re-run for a completed session', async () => {
    vi.mocked(getChat).mockResolvedValue(
      makeDetail({
        session: { step: 'completed', name: 'Add authentication', is_research: false, is_chat: true },
      }),
    );

    render(<ChatPanel taskId="CH-1" />);

    await screen.findByText('CH-1: Add authentication');
    expect(screen.queryByText('Re-run')).not.toBeInTheDocument();
  });

  it('requests a rerun without touching the session status', async () => {
    vi.mocked(getChat).mockResolvedValue(
      makeDetail({
        session: { step: 'awaiting_input', name: 'Add authentication', is_research: false, is_chat: true },
      }),
    );
    vi.mocked(rerunChat).mockResolvedValue({ resumed: true });

    render(<ChatPanel taskId="CH-1" />);

    fireEvent.click(await screen.findByText('Re-run'));
    await waitFor(() => {
      expect(rerunChat).toHaveBeenCalledWith('CH-1');
    });
  });

  it('offers re-run for a timed_out session and requests a rerun', async () => {
    vi.mocked(getChat).mockResolvedValue(
      makeDetail({
        session: { step: 'timed_out', name: 'Add authentication', is_research: false, is_chat: true },
      }),
    );
    vi.mocked(rerunChat).mockResolvedValue({ resumed: true });

    render(<ChatPanel taskId="CH-1" />);

    fireEvent.click(await screen.findByText('Re-run'));
    await waitFor(() => {
      expect(rerunChat).toHaveBeenCalledWith('CH-1');
    });
  });

  it('renders load errors from polling', async () => {
    vi.mocked(getChat).mockRejectedValue(new Error('getChat boom'));

    render(<ChatPanel taskId="CH-1" />);

    expect(await screen.findByText('getChat boom')).toBeInTheDocument();
  });

  it('keeps an action error when a later poll succeeds', async () => {
    vi.mocked(getChat).mockResolvedValue(
      makeDetail({
        session: { step: 'failed', name: 'Add authentication', is_research: false, is_chat: true },
      }),
    );
    const intervalSpy = vi.spyOn(globalThis, 'setInterval');

    render(<ChatPanel taskId="CH-1" />);
    await screen.findByText('CH-1: Add authentication');
    const poll = intervalSpy.mock.calls.find(([, delay]) => delay === 5000)?.[0] as () => Promise<void>;

    vi.mocked(rerunChat).mockRejectedValue(new Error('rerun failed'));
    fireEvent.click(screen.getByText('Re-run'));
    expect(await screen.findByText('rerun failed')).toBeInTheDocument();

    await act(async () => {
      await poll();
    });

    expect(screen.getByText('rerun failed')).toBeInTheDocument();
    expect(screen.queryByText('Failed to load chat')).not.toBeInTheDocument();
    intervalSpy.mockRestore();
  });

  it('clears the action error when a new action starts', async () => {
    vi.mocked(getChat).mockResolvedValue(
      makeDetail({
        session: { step: 'failed', name: 'Add authentication', is_research: false, is_chat: true },
      }),
    );

    render(<ChatPanel taskId="CH-1" />);
    await screen.findByText('CH-1: Add authentication');

    vi.mocked(rerunChat).mockRejectedValueOnce(new Error('rerun failed'));
    fireEvent.click(screen.getByText('Re-run'));
    expect(await screen.findByText('rerun failed')).toBeInTheDocument();

    vi.mocked(rerunChat).mockImplementationOnce(() => new Promise<never>(() => {}));
    fireEvent.click(screen.getByText('Re-run'));

    await waitFor(() => {
      expect(screen.queryByText('rerun failed')).not.toBeInTheDocument();
    });
  });

  it('clears the action error when the task changes', async () => {
    vi.mocked(getChat).mockResolvedValue(
      makeDetail({
        session: { step: 'failed', name: 'Add authentication', is_research: false, is_chat: true },
      }),
    );

    const { rerender } = render(<ChatPanel taskId="CH-1" />);
    await screen.findByText('CH-1: Add authentication');

    vi.mocked(rerunChat).mockRejectedValue(new Error('rerun failed'));
    fireEvent.click(screen.getByText('Re-run'));
    expect(await screen.findByText('rerun failed')).toBeInTheDocument();

    const next = makeDetail();
    next.chat = { ...next.chat, id: 'CH-2', identifier: 'CH-2', title: 'Second chat' };
    vi.mocked(getChat).mockResolvedValue(next);

    rerender(<ChatPanel taskId="CH-2" />);

    await waitFor(() => {
      expect(screen.queryByText('rerun failed')).not.toBeInTheDocument();
    });
  });

  it('renders one answer input per question', async () => {
    vi.mocked(getChat).mockResolvedValue(
      makeDetail({
        messages: [
          makeMessage({ id: 'q1', kind: 'question', body: '## Question:\nFirst?' }),
          makeMessage({ id: 'q2', kind: 'question', body: '## Question:\nSecond?' }),
        ],
      }),
    );

    render(<ChatPanel taskId="CH-1" />);

    await screen.findByText('First?');
    expect(screen.getByText('Second?')).toBeInTheDocument();
    expect(screen.getAllByPlaceholderText('Your answer...')).toHaveLength(2);
    expect(screen.getAllByText('Answer')).toHaveLength(2);
  });

  it('posts an answer to its question without rerunning the workflow', async () => {
    vi.mocked(getChat).mockResolvedValue(
      makeDetail({
        messages: [makeMessage({ id: 'q1', kind: 'question', body: '## Question:\nWhich database?' })],
      }),
    );
    vi.mocked(postQuestionAnswer).mockResolvedValue({
      message: makeMessage({ id: 'a1', kind: 'answer', body: 'Postgres', related_id: 'q1' }),
    });

    render(<ChatPanel taskId="CH-1" />);

    const input = await screen.findByPlaceholderText('Your answer...');
    fireEvent.change(input, { target: { value: 'Postgres' } });
    fireEvent.click(screen.getByText('Answer'));

    await waitFor(() => {
      expect(postQuestionAnswer).toHaveBeenCalledWith('CH-1', 'q1', 'Postgres');
    });
    expect(rerunChat).not.toHaveBeenCalled();
  });

  it('renders stored answers under their question', async () => {
    vi.mocked(getChat).mockResolvedValue(
      makeDetail({
        messages: [
          makeMessage({ id: 'q1', kind: 'question', body: '## Question:\nWhich database?' }),
          makeMessage({ id: 'a1', kind: 'answer', body: 'Postgres', related_id: 'q1', is_system: false }),
        ],
      }),
    );

    render(<ChatPanel taskId="CH-1" />);

    expect(await screen.findByText('Postgres')).toBeInTheDocument();
    expect(screen.getAllByText('Answer').length).toBeGreaterThan(0);
  });

  it('renders an editable form for a draft chat', async () => {
    vi.mocked(getChat).mockResolvedValue(draftDetail());

    const { container } = render(<ChatPanel taskId="CH-1" />);

    expect(await screen.findByLabelText('Title')).toHaveValue('Add authentication');
    expect(screen.getByLabelText('Description')).toHaveValue('Wire up login');
    expect(screen.getByLabelText('Tags')).toHaveValue('Backend');
    expect(container.querySelector('.chat-description')).toBeNull();
  });

  it('saves the draft fields and refreshes the chat', async () => {
    vi.mocked(getChat).mockResolvedValue(draftDetail());
    vi.mocked(updateChat).mockResolvedValue(makeDetail().chat);

    render(<ChatPanel taskId="CH-1" />);

    const title = await screen.findByLabelText('Title');
    fireEvent.change(title, { target: { value: 'Renamed chat' } });
    fireEvent.change(screen.getByLabelText('Description'), {
      target: { value: 'New description' },
    });
    fireEvent.change(screen.getByLabelText('Tags'), {
      target: { value: 'Frontend, Backend' },
    });
    fireEvent.click(screen.getByText('Save'));

    await waitFor(() => {
      expect(updateChat).toHaveBeenCalledWith('CH-1', {
        title: 'Renamed chat',
        description: 'New description',
        tags: ['Frontend', 'Backend'],
      });
    });
  });

  it('offers Run only for a draft chat and starts it', async () => {
    vi.mocked(getChat).mockResolvedValue(draftDetail());
    vi.mocked(runChat).mockResolvedValue({ started: true });

    render(<ChatPanel taskId="CH-1" />);

    fireEvent.click(await screen.findByText('Run'));
    await waitFor(() => {
      expect(runChat).toHaveBeenCalledWith('CH-1');
    });
    expect(screen.queryByText('Re-run')).not.toBeInTheDocument();
  });

  it('renders neither the editor nor Run for a non-draft chat', async () => {
    vi.mocked(getChat).mockResolvedValue(makeDetail());

    render(<ChatPanel taskId="CH-1" />);

    expect(await screen.findByText('Wire up login')).toBeInTheDocument();
    expect(screen.queryByLabelText('Title')).not.toBeInTheDocument();
    expect(screen.queryByText('Run')).not.toBeInTheDocument();
  });
});
