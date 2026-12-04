import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, act } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import { DeployBadge } from "./DeployBadge";
import * as api from "../services/api";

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
      if (prop === "onmessage") {
        onmessage = value;
      } else if (prop === "onopen") {
        onopen = value;
      } else if (prop === "onclose") {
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
    triggerOpen: () => onopen?.(),
    triggerClose: (code = 1006) => onclose?.({ code } as CloseEvent),
    triggerMessage: (data: string) => onmessage?.(new MessageEvent("message", { data })),
  };
}

const INFO_IDLE: api.AppInfo = {
  version: "1.21.3",
  deploy: { updated: 4, busy: 0, total: 4, target_revision: "abcdef1234", state: "completed" },
};

const INFO_BUSY: api.AppInfo = {
  version: "1.21.3",
  deploy: { updated: 1, busy: 1, total: 2, target_revision: "abcdef1234", state: "updating" },
};

describe("DeployBadge", () => {
  let wsMock: ReturnType<typeof createMockWebSocket>;
  let wsConstructor: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    localStorage.setItem("auth_token", "test-token");
    wsMock = createMockWebSocket();
    wsConstructor = vi.fn(() => wsMock.mockWebSocket);
    vi.stubGlobal("WebSocket", wsConstructor);
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("renders the version and idle when no worker is busy", async () => {
    vi.spyOn(api, "getAppInfo").mockResolvedValue(INFO_IDLE);

    render(<DeployBadge />);

    expect(await screen.findByText("v1.21.3")).toBeInTheDocument();
    expect(await screen.findByText("idle")).toBeInTheDocument();
  });

  it("renders the updated and busy counts during a rollout", async () => {
    vi.spyOn(api, "getAppInfo").mockResolvedValue(INFO_BUSY);

    render(<DeployBadge />);

    expect(await screen.findByText("1 updated / 1 busy")).toBeInTheDocument();
  });

  it("applies a deploy websocket envelope to the badge", async () => {
    vi.spyOn(api, "getAppInfo").mockResolvedValue(INFO_IDLE);

    render(<DeployBadge />);
    expect(await screen.findByText("idle")).toBeInTheDocument();

    await act(async () => {
      wsMock.triggerOpen();
      wsMock.triggerMessage(
        JSON.stringify({
          type: "deploy",
          data: { updated: 3, busy: 1, total: 4, target_revision: "abcdef1234", state: "updating" },
        }),
      );
    });

    expect(await screen.findByText("3 updated / 1 busy")).toBeInTheDocument();
    expect(screen.queryByText("idle")).not.toBeInTheDocument();
  });

  it("keeps a stream status that arrived while a REST refresh was in flight", async () => {
    let resolveRefresh: (info: api.AppInfo | null) => void = () => undefined;
    const refresh = new Promise<api.AppInfo | null>((resolve) => {
      resolveRefresh = resolve;
    });
    vi.spyOn(api, "getAppInfo")
      .mockResolvedValueOnce(INFO_IDLE)
      .mockReturnValueOnce(refresh)
      .mockResolvedValue(INFO_IDLE);

    render(<DeployBadge />);
    expect(await screen.findByText("idle")).toBeInTheDocument();

    await act(async () => {
      wsMock.triggerOpen();
      wsMock.triggerMessage(
        JSON.stringify({
          type: "deploy",
          data: { updated: 1, busy: 1, total: 2, target_revision: "abcdef1234", state: "updating" },
        }),
      );
    });
    expect(await screen.findByText("1 updated / 1 busy")).toBeInTheDocument();

    await act(async () => {
      resolveRefresh(INFO_IDLE);
    });

    expect(screen.getByText("1 updated / 1 busy")).toBeInTheDocument();
    expect(screen.queryByText("idle")).not.toBeInTheDocument();
  });

  it("stores the version when the connection refresh succeeds", async () => {
    vi.spyOn(api, "getAppInfo").mockResolvedValueOnce(null).mockResolvedValue(INFO_IDLE);

    render(<DeployBadge />);
    await act(async () => undefined);
    expect(screen.queryByText("v1.21.3")).not.toBeInTheDocument();

    await act(async () => {
      wsMock.triggerOpen();
    });

    expect(await screen.findByText("v1.21.3")).toBeInTheDocument();
    expect(await screen.findByText("idle")).toBeInTheDocument();
  });

  it("grows the reconnect backoff until a deploy message arrives", async () => {
    vi.useFakeTimers();
    try {
      vi.spyOn(Math, "random").mockReturnValue(0);
      vi.spyOn(api, "getAppInfo").mockResolvedValue(INFO_IDLE);

      render(<DeployBadge />);
      await act(async () => undefined);
      expect(wsConstructor.mock.calls.length).toBe(1);

      act(() => {
        wsMock.triggerOpen();
        wsMock.triggerClose(1006);
      });
      await act(async () => {
        vi.advanceTimersByTime(1000);
      });
      expect(wsConstructor.mock.calls.length).toBe(2);

      act(() => {
        wsMock.triggerOpen();
        wsMock.triggerClose(1006);
      });
      await act(async () => {
        vi.advanceTimersByTime(1000);
      });
      expect(wsConstructor.mock.calls.length).toBe(2);

      await act(async () => {
        vi.advanceTimersByTime(1000);
      });
      expect(wsConstructor.mock.calls.length).toBe(3);

      await act(async () => {
        wsMock.triggerOpen();
        wsMock.triggerMessage(
          JSON.stringify({
            type: "deploy",
            data: { updated: 3, busy: 1, total: 4, target_revision: "abcdef1234", state: "updating" },
          }),
        );
        wsMock.triggerClose(1006);
      });
      await act(async () => {
        vi.advanceTimersByTime(1000);
      });
      expect(wsConstructor.mock.calls.length).toBe(4);
    } finally {
      vi.useRealTimers();
    }
  });

  it("polls for the status when the websocket cannot connect", async () => {
    vi.useFakeTimers();
    try {
      const spy = vi
        .spyOn(api, "getAppInfo")
        .mockResolvedValueOnce(INFO_IDLE)
        .mockResolvedValueOnce(INFO_BUSY);

      render(<DeployBadge />);
      await act(async () => undefined);
      expect(screen.getByText("idle")).toBeInTheDocument();

      await act(async () => {
        vi.advanceTimersByTime(15000);
      });

      expect(spy.mock.calls.length).toBeGreaterThan(1);
      expect(screen.getByText("1 updated / 1 busy")).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });
});
