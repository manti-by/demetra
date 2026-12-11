import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { useState } from 'react';
import { render, screen, act } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { LogConsole } from './LogConsole';

const originalScrollIntoView = HTMLElement.prototype.scrollIntoView;

function createMockWebSocket() {
  let onmessage: ((event: MessageEvent) => void) | null = null;
  let onopen: (() => void) | null = null;
  let onclose: ((event: CloseEvent) => void) | null = null;

  const ws = {
    onopen: null as (() => void) | null,
    onmessage: null as ((event: MessageEvent) => void) | null,
    onclose: null as ((event: CloseEvent) => void) | null,
    onerror: null as (() => void) | null,
    close: vi.fn(),
    send: vi.fn(),
  };

  const mockWebSocket = new Proxy(ws, {
    set(target, prop, value) {
      if (prop === 'onmessage') {
        onmessage = value;
      } else if (prop === 'onopen') {
        onopen = value;
      } else if (prop === 'onclose') {
        onclose = value;
      }
      (target as any)[prop] = value;
      return true;
    },
    get(target, prop) {
      return (target as any)[prop];
    },
  });

  return {
    mockWebSocket,
    triggerOpen: () => {
      onopen?.();
    },
    triggerClose: (code = 1006) => {
      onclose?.({ code } as CloseEvent);
    },
    triggerMessage: (data: string) => {
      onmessage?.(new MessageEvent('message', { data }));
    },
  };
}

vi.mock('../services/api', () => ({
  getSessions: vi.fn().mockResolvedValue([]),
  deleteSession: vi.fn(),
}));

describe('LogConsole', () => {
  let scrollIntoViewSpy: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.setItem('auth_token', 'test-token');
    scrollIntoViewSpy = vi.fn();
    HTMLElement.prototype.scrollIntoView = scrollIntoViewSpy;
  });

  afterEach(() => {
    HTMLElement.prototype.scrollIntoView = originalScrollIntoView;
  });

  it('renders the session state flow by default', () => {
    const wsMock = createMockWebSocket();

    vi.stubGlobal('WebSocket', vi.fn(() => wsMock.mockWebSocket));

    const { container } = render(
      <LogConsole taskId="task-123" onSessionStatus={vi.fn()} />,
    );

    expect(container.querySelector('.session-flow')).not.toBeNull();

    vi.unstubAllGlobals();
  });

  it('omits the session state flow when showFlow is false', () => {
    const wsMock = createMockWebSocket();

    vi.stubGlobal('WebSocket', vi.fn(() => wsMock.mockWebSocket));

    const { container } = render(
      <LogConsole taskId="task-123" onSessionStatus={vi.fn()} showFlow={false} />,
    );

    expect(container.querySelector('.session-flow')).toBeNull();

    vi.unstubAllGlobals();
  });

  it('renders select session prompt when no taskId', () => {
    render(
      <LogConsole
        taskId={null}
        onDeleteSession={vi.fn()}
        onSessionStatus={vi.fn()}
      />,
    );
    expect(screen.getByText('Select a session')).toBeInTheDocument();
  });

  it('parses log envelope and appends to console', async () => {
    const wsMock = createMockWebSocket();

    vi.stubGlobal('WebSocket', vi.fn(() => wsMock.mockWebSocket));

    const onSessionStatus = vi.fn();

    render(
      <LogConsole
        taskId="task-123"
        onDeleteSession={vi.fn()}
        onSessionStatus={onSessionStatus}
      />,
    );

    // Simulate auth token
    localStorage.setItem('auth_token', 'test-token');

    // Re-render after storage change
    act(() => {
      wsMock.triggerOpen();
    });

    act(() => {
      wsMock.triggerMessage(
        JSON.stringify({ type: 'log', data: { text: 'hello world' } }),
      );
    });

    expect(screen.getByText('hello world')).toBeInTheDocument();
    expect(onSessionStatus).not.toHaveBeenCalled();

    vi.unstubAllGlobals();
  });

  it('parses status envelope and calls onSessionStatus', () => {
    const wsMock = createMockWebSocket();

    vi.stubGlobal('WebSocket', vi.fn(() => wsMock.mockWebSocket));

    const onSessionStatus = vi.fn();

    render(
      <LogConsole
        taskId="task-123"
        onDeleteSession={vi.fn()}
        onSessionStatus={onSessionStatus}
      />,
    );

    localStorage.setItem('auth_token', 'test-token');

    act(() => {
      wsMock.triggerOpen();
    });

    act(() => {
      wsMock.triggerMessage(
        JSON.stringify({ type: 'status', data: { step: 'build', name: 'Test' } }),
      );
    });

    expect(onSessionStatus).toHaveBeenCalledWith('task-123', {
      step: 'build',
      name: 'Test',
    });

    vi.unstubAllGlobals();
  });

  it('clears logs when status step is deleted', () => {
    const wsMock = createMockWebSocket();

    vi.stubGlobal('WebSocket', vi.fn(() => wsMock.mockWebSocket));

    const onSessionStatus = vi.fn();

    render(
      <LogConsole
        taskId="task-123"
        onDeleteSession={vi.fn()}
        onSessionStatus={onSessionStatus}
      />,
    );

    localStorage.setItem('auth_token', 'test-token');

    act(() => {
      wsMock.triggerOpen();
    });

    // Add a log line first
    act(() => {
      wsMock.triggerMessage(
        JSON.stringify({ type: 'log', data: { text: 'some log' } }),
      );
    });

    expect(screen.getByText('some log')).toBeInTheDocument();

    // Send deleted status
    act(() => {
      wsMock.triggerMessage(
        JSON.stringify({ type: 'status', data: { step: 'deleted' } }),
      );
    });

    // Log should be cleared, showing empty state
    expect(screen.getByText('Waiting for log events...')).toBeInTheDocument();

    vi.unstubAllGlobals();
  });

  it('scrolls to the bottom when a new log record is received', () => {
    const wsMock = createMockWebSocket();

    vi.stubGlobal('WebSocket', vi.fn(() => wsMock.mockWebSocket));

    render(
      <LogConsole
        taskId="task-123"
        onDeleteSession={vi.fn()}
        onSessionStatus={vi.fn()}
      />,
    );

    act(() => {
      wsMock.triggerOpen();
    });

    scrollIntoViewSpy.mockClear();

    act(() => {
      wsMock.triggerMessage(
        JSON.stringify({ type: 'log', data: { text: 'tail record' } }),
      );
    });

    expect(scrollIntoViewSpy).toHaveBeenCalledWith({ behavior: 'instant' });

    vi.unstubAllGlobals();
  });

  it('scrolls to the bottom when the session changes', () => {
    const wsMock = createMockWebSocket();

    vi.stubGlobal('WebSocket', vi.fn(() => wsMock.mockWebSocket));

    const onSessionStatus = vi.fn();

    const { rerender } = render(
      <LogConsole
        taskId="task-1"
        onDeleteSession={vi.fn()}
        onSessionStatus={onSessionStatus}
      />,
    );

    scrollIntoViewSpy.mockClear();

    rerender(
      <LogConsole
        taskId="task-2"
        onDeleteSession={vi.fn()}
        onSessionStatus={onSessionStatus}
      />,
    );

    expect(scrollIntoViewSpy).toHaveBeenCalledTimes(2);
    expect(scrollIntoViewSpy).toHaveBeenLastCalledWith({ behavior: 'instant' });

    vi.unstubAllGlobals();
  });

  it('reconnects after the socket closes', () => {
    vi.useFakeTimers();
    const wsMock = createMockWebSocket();
    const factory = vi.fn(() => wsMock.mockWebSocket);
    vi.stubGlobal('WebSocket', factory);

    render(<LogConsole taskId="task-123" onSessionStatus={vi.fn()} />);

    act(() => {
      wsMock.triggerClose();
    });
    act(() => {
      vi.advanceTimersByTime(1300);
    });

    expect(factory).toHaveBeenCalledTimes(2);

    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('backs off exponentially and resets after a successful open', () => {
    vi.useFakeTimers();
    const wsMock = createMockWebSocket();
    const factory = vi.fn(() => wsMock.mockWebSocket);
    vi.stubGlobal('WebSocket', factory);

    render(<LogConsole taskId="task-123" onSessionStatus={vi.fn()} />);

    act(() => {
      wsMock.triggerClose();
    });
    act(() => {
      vi.advanceTimersByTime(1300);
    });
    expect(factory).toHaveBeenCalledTimes(2);

    act(() => {
      wsMock.triggerClose();
    });
    act(() => {
      vi.advanceTimersByTime(1300);
    });
    expect(factory).toHaveBeenCalledTimes(2);

    act(() => {
      vi.advanceTimersByTime(1400);
    });
    expect(factory).toHaveBeenCalledTimes(3);

    act(() => {
      wsMock.triggerOpen();
    });
    act(() => {
      wsMock.triggerClose();
    });
    act(() => {
      vi.advanceTimersByTime(1300);
    });
    expect(factory).toHaveBeenCalledTimes(4);

    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('does not reconnect after a permanent rejection', () => {
    vi.useFakeTimers();
    const wsMock = createMockWebSocket();
    const factory = vi.fn(() => wsMock.mockWebSocket);
    vi.stubGlobal('WebSocket', factory);

    render(<LogConsole taskId="task-123" onSessionStatus={vi.fn()} />);

    act(() => {
      wsMock.triggerClose(4004);
    });
    act(() => {
      vi.advanceTimersByTime(60000);
    });

    expect(factory).toHaveBeenCalledTimes(1);

    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('retries after a recoverable stream error', () => {
    vi.useFakeTimers();
    const wsMock = createMockWebSocket();
    const factory = vi.fn(() => wsMock.mockWebSocket);
    vi.stubGlobal('WebSocket', factory);

    render(<LogConsole taskId="task-123" onSessionStatus={vi.fn()} />);

    act(() => {
      wsMock.triggerClose(4002);
    });
    act(() => {
      vi.advanceTimersByTime(1300);
    });

    expect(factory).toHaveBeenCalledTimes(2);

    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('replaces the buffered logs when the socket reconnects', () => {
    vi.useFakeTimers();
    const wsMock = createMockWebSocket();
    const factory = vi.fn(() => wsMock.mockWebSocket);
    vi.stubGlobal('WebSocket', factory);

    render(<LogConsole taskId="task-123" onSessionStatus={vi.fn()} />);

    act(() => {
      wsMock.triggerOpen();
    });
    act(() => {
      wsMock.triggerMessage(
        JSON.stringify({ type: 'log', data: { text: 'replayed line' } }),
      );
    });
    expect(screen.getByText('replayed line')).toBeInTheDocument();

    act(() => {
      wsMock.triggerClose();
    });
    act(() => {
      vi.advanceTimersByTime(1300);
    });
    act(() => {
      wsMock.triggerOpen();
    });
    act(() => {
      wsMock.triggerMessage(
        JSON.stringify({ type: 'log', data: { text: 'replayed line' } }),
      );
    });

    expect(screen.getAllByText('replayed line')).toHaveLength(1);

    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('does not reconnect after being unmounted', () => {
    vi.useFakeTimers();
    const wsMock = createMockWebSocket();
    const factory = vi.fn(() => wsMock.mockWebSocket);
    vi.stubGlobal('WebSocket', factory);

    const { unmount } = render(
      <LogConsole taskId="task-123" onSessionStatus={vi.fn()} />,
    );

    unmount();

    act(() => {
      wsMock.triggerClose();
    });
    act(() => {
      vi.advanceTimersByTime(60000);
    });

    expect(factory).toHaveBeenCalledTimes(1);

    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('does not reconnect after the session is deleted', () => {
    vi.useFakeTimers();
    const wsMock = createMockWebSocket();
    const factory = vi.fn(() => wsMock.mockWebSocket);
    vi.stubGlobal('WebSocket', factory);

    render(<LogConsole taskId="task-123" onSessionStatus={vi.fn()} />);

    act(() => {
      wsMock.triggerMessage(
        JSON.stringify({ type: 'status', data: { step: 'deleted' } }),
      );
    });
    act(() => {
      wsMock.triggerClose();
    });
    act(() => {
      vi.advanceTimersByTime(60000);
    });

    expect(factory).toHaveBeenCalledTimes(1);

    vi.useRealTimers();
    vi.unstubAllGlobals();
  });
});

describe('LogConsole active agent steps', () => {
  beforeEach(() => {
    localStorage.setItem('auth_token', 'test-token');
    HTMLElement.prototype.scrollIntoView = vi.fn();
  });

  afterEach(() => {
    HTMLElement.prototype.scrollIntoView = originalScrollIntoView;
    vi.unstubAllGlobals();
  });

  it('passes the active steps of a status envelope to onSessionStatus', () => {
    const wsMock = createMockWebSocket();
    vi.stubGlobal('WebSocket', vi.fn(() => wsMock.mockWebSocket));
    const onSessionStatus = vi.fn();

    render(<LogConsole taskId="task-123" onSessionStatus={onSessionStatus} />);

    act(() => {
      wsMock.triggerMessage(
        JSON.stringify({
          type: 'status',
          data: { step: 'build', name: 'Test', active_steps: ['build', 'tests'] },
        }),
      );
    });

    expect(onSessionStatus).toHaveBeenCalledWith(
      'task-123',
      expect.objectContaining({
        step: 'build',
        name: 'Test',
        active_steps: ['build', 'tests'],
      }),
    );
  });

  it('keeps the envelope without active steps working', () => {
    const wsMock = createMockWebSocket();
    vi.stubGlobal('WebSocket', vi.fn(() => wsMock.mockWebSocket));
    const onSessionStatus = vi.fn();

    render(<LogConsole taskId="task-123" onSessionStatus={onSessionStatus} />);

    act(() => {
      wsMock.triggerMessage(
        JSON.stringify({ type: 'status', data: { step: 'plan', name: 'Test' } }),
      );
    });

    expect(onSessionStatus).toHaveBeenCalledWith(
      'task-123',
      expect.objectContaining({ step: 'plan', name: 'Test' }),
    );
  });

  function StatusHarness() {
    const [status, setStatus] = useState<{
      step?: string;
      active_steps?: string[];
    }>({});

    return (
      <LogConsole
        taskId="task-123"
        step={status.step ?? null}
        activeSteps={status.active_steps ?? null}
        onSessionStatus={(_taskId, data) => {
          setStatus({ step: data.step, active_steps: data.active_steps });
        }}
      />
    );
  }

  it('draws both agents once the status envelope arrives', () => {
    const wsMock = createMockWebSocket();
    vi.stubGlobal('WebSocket', vi.fn(() => wsMock.mockWebSocket));

    const { container } = render(<StatusHarness />);

    act(() => {
      wsMock.triggerMessage(
        JSON.stringify({
          type: 'status',
          data: { step: 'build', name: 'Test', active_steps: ['build', 'tests'] },
        }),
      );
    });

    expect(container.querySelector('[data-node="build"]')).toHaveAttribute(
      'data-state',
      'active',
    );
    expect(container.querySelector('[data-node="tests"]')).toHaveAttribute(
      'data-state',
      'active',
    );
  });

  function FlowLabelHarness() {
    const [status, setStatus] = useState<{
      step?: string;
      labels?: string[];
    }>({});

    return (
      <LogConsole
        taskId="task-123"
        step={status.step ?? null}
        labels={status.labels ?? null}
        onSessionStatus={(_taskId, data) => {
          setStatus({ step: data.step, labels: data.labels });
        }}
      />
    );
  }

  it('draws the simple chain for a FastTrack status envelope', () => {
    const wsMock = createMockWebSocket();
    vi.stubGlobal('WebSocket', vi.fn(() => wsMock.mockWebSocket));

    const { container } = render(<FlowLabelHarness />);

    act(() => {
      wsMock.triggerMessage(
        JSON.stringify({
          type: 'status',
          data: { step: 'build', name: 'Test', labels: ['FastTrack'] },
        }),
      );
    });

    expect(container.querySelector('[data-node="plan"]')).not.toBeNull();
    expect(container.querySelector('[data-node="test-plan"]')).toBeNull();
    expect(container.querySelector('[data-node="tests"]')).toBeNull();
    expect(container.querySelector('[data-node="merged"]')).toBeNull();
  });

  it('draws the complex chain for a FullFlow status envelope', () => {
    const wsMock = createMockWebSocket();
    vi.stubGlobal('WebSocket', vi.fn(() => wsMock.mockWebSocket));

    const { container } = render(<FlowLabelHarness />);

    act(() => {
      wsMock.triggerMessage(
        JSON.stringify({
          type: 'status',
          data: { step: 'build', name: 'Test', labels: ['FullFlow'] },
        }),
      );
    });

    expect(container.querySelector('[data-node="test-plan"]')).not.toBeNull();
    expect(container.querySelector('[data-node="tests"]')).not.toBeNull();
    expect(container.querySelector('[data-node="merged"]')).not.toBeNull();
  });
});
