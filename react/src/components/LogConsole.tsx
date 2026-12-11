import { useEffect, useRef, useState, useCallback, useMemo, memo } from "react";
import { SessionStateFlow } from "./SessionStateFlow";
import type { FeedbackLoops } from "../services/api";

const API_URL = import.meta.env.VITE_API_URL || "";
const MAX_LOGS = 200;
const RECONNECT_BASE_DELAY = 1000;
const RECONNECT_MAX_DELAY = 30000;
const RECONNECT_JITTER = 0.25;
const PERMANENT_CLOSE_CODES = new Set([4000, 4001, 4003, 4004]);

function generateId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

interface LogMessage {
  id: string;
  timestamp: string;
  message: string;
  type: "info" | "error" | "success";
}

const LogLine = memo(({ log }: { log: LogMessage }) => (
  <div className={`log-line ${log.type}`}>
    <span className="log-message">{log.message}</span>
  </div>
));

const EmptyLog = () => (
  <div className="log-empty">Waiting for log events...</div>
);

const SelectSession = () => <div className="log-empty">Select a session</div>;

export interface SessionStatusData {
  step: string;
  name?: string;
  is_research?: boolean;
  feedback_loops?: FeedbackLoops;
  active_steps?: string[];
  labels?: string[];
}

interface LogConsoleProps {
  taskId?: string | null;
  sessionName?: string | null;
  step?: string | null;
  isResearch?: boolean;
  feedbackLoops?: FeedbackLoops | null;
  activeSteps?: string[] | null;
  labels?: string[] | null;
  onDeleteSession?: (taskId: string) => void;
  onSessionStatus?: (taskId: string, data: SessionStatusData) => void;
  onFlowStepClick?: (step: string | null) => void;
  showFlow?: boolean;
}

export function LogConsole({
  taskId,
  sessionName,
  step,
  isResearch,
  feedbackLoops,
  activeSteps,
  labels,
  onDeleteSession,
  onSessionStatus,
  onFlowStepClick,
  showFlow = true,
}: LogConsoleProps) {
  const [logs, setLogs] = useState<LogMessage[]>([]);
  const [connected, setConnected] = useState(false);
  const wsRef = useRef<WebSocket | null>(null);
  const logsEndRef = useRef<HTMLDivElement>(null);
  const tokenRef = useRef<string | null>(null);
  const onSessionStatusRef = useRef(onSessionStatus);
  onSessionStatusRef.current = onSessionStatus;

  useEffect(() => {
    if (!taskId) return;

    const cachedToken = localStorage.getItem("auth_token");
    tokenRef.current = cachedToken;

    setLogs([]);
    const params = new URLSearchParams({ task_id: taskId });
    if (cachedToken && import.meta.env.DEV) {
      params.set("token", cachedToken);
    }
    const wsUrl = `${API_URL.replace(/^http/, "ws")}/ws/v1/watcher/logs?${params}`;

    let retryTimer: ReturnType<typeof setTimeout> | null = null;
    let reconnectAttempt = 0;
    let disposed = false;
    let streamEnded = false;

    const addLog = (log: LogMessage) => {
      setLogs((prev) => [...prev.slice(-MAX_LOGS), log]);
    };

    const handleMessage = (event: MessageEvent) => {
      try {
        const envelope = JSON.parse(event.data);
        const { type, data } = envelope;
        switch (type) {
          case "log": {
            const text = data?.text ?? "";
            if (text) {
              addLog({
                id: generateId(),
                message: text,
                type: "info",
                timestamp: new Date().toISOString(),
              });
            }
            break;
          }
          case "status": {
            if (data?.step === "deleted") {
              streamEnded = true;
              setLogs([]);
              setConnected(false);
            }
            if (taskId) {
              onSessionStatusRef.current?.(taskId, {
                step: data?.step ?? "",
                name: data?.name,
                is_research: data?.is_research,
                feedback_loops: data?.feedback_loops,
                active_steps: data?.active_steps,
                labels: data?.labels,
              });
            }
            break;
          }
        }
      } catch {
        addLog({
          id: generateId(),
          message: event.data,
          type: "info",
          timestamp: new Date().toISOString(),
        });
      }
    };

    const scheduleReconnect = () => {
      if (disposed || streamEnded || retryTimer !== null) return;
      const delay = Math.min(
        RECONNECT_BASE_DELAY * 2 ** reconnectAttempt,
        RECONNECT_MAX_DELAY,
      );
      reconnectAttempt += 1;
      retryTimer = setTimeout(
        () => {
          retryTimer = null;
          connect();
        },
        delay * (1 + Math.random() * RECONNECT_JITTER),
      );
    };

    function connect() {
      const ws = new WebSocket(wsUrl);
      wsRef.current = ws;

      ws.onopen = () => {
        reconnectAttempt = 0;
        // The server replays the recent history on every connection, so the
        // previous buffer is dropped before it to avoid duplicating lines.
        setLogs([]);
        setConnected(true);
      };
      ws.onclose = (event) => {
        setConnected(false);
        if (PERMANENT_CLOSE_CODES.has(event.code)) {
          // The endpoint rejects permanently (invalid task id, auth, ownership)
          // with a 4xxx code; retrying would loop forever. A 4002 stream error
          // is transient and retries with the backoff below.
          streamEnded = true;
        }
        scheduleReconnect();
      };
      ws.onerror = () => setConnected(false);
      ws.onmessage = handleMessage;
    }

    connect();

    return () => {
      disposed = true;
      if (retryTimer !== null) {
        clearTimeout(retryTimer);
        retryTimer = null;
      }
      wsRef.current?.close();
      wsRef.current = null;
    };
  }, [taskId, onSessionStatus]);

  useEffect(() => {
    if (logsEndRef.current && typeof logsEndRef.current.scrollIntoView === 'function') {
      logsEndRef.current.scrollIntoView({ behavior: "instant" as ScrollBehavior });
    }
  }, [taskId, logs]);

  const clearLogs = useCallback((e: React.MouseEvent) => {
    e.stopPropagation();
    setLogs([]);
  }, []);

  const logElements = useMemo(
    () => logs.map((log) => <LogLine key={log.id} log={log} />),
    [logs],
  );

  const indicatorClass = connected
    ? "log-indicator connected"
    : "log-indicator";

  const logTitle = taskId
    ? (sessionName && sessionName.trim()) ? sessionName : `Session: ${taskId.slice(0, 8)}`
    : "Session Logs";

  return (
    <div className="log-console">
      <div className="log-header">
        <span className="log-title">
          <span className={indicatorClass} />
          {logTitle}
        </span>
        <div className="log-actions">
          {taskId && onDeleteSession && (
            <button
              className="log-btn log-btn-delete"
              onClick={() => onDeleteSession(taskId)}
            >
              Delete
            </button>
          )}
          <button className="log-btn" onClick={clearLogs}>
            Clear
          </button>
        </div>
      </div>
      {taskId && showFlow && (
        <SessionStateFlow
          key={taskId}
          step={step}
          activeSteps={activeSteps}
          isResearch={isResearch}
          feedbackLoops={feedbackLoops}
          labels={labels}
          onStepClick={onFlowStepClick}
        />
      )}
      <div className="log-content">
        {!taskId ? (
          <SelectSession />
        ) : logs.length === 0 ? (
          <EmptyLog />
        ) : (
          logElements
        )}
        <div ref={logsEndRef} />
      </div>
    </div>
  );
}

export default LogConsole;
