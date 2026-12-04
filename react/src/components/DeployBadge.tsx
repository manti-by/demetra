import { useEffect, useRef, useState } from "react";
import { getAppInfo, type DeployStatus } from "../services/api";

const API_URL = import.meta.env.VITE_API_URL || "";
const RECONNECT_BASE_DELAY = 1000;
const RECONNECT_MAX_DELAY = 30000;
const RECONNECT_JITTER = 0.25;
// A 4000/4003/4004 close is permanent (bad request, forbidden, missing), so
// retrying would loop forever. A 4001 close means "not authenticated" and is
// retryable, so the socket upgrades on its own once the user logs in without a
// page reload.
const PERMANENT_CLOSE_CODES = new Set([4000, 4003, 4004]);
const POLL_INTERVAL = 15000;

function deployLabel(deploy: DeployStatus): string {
  if (deploy.busy === 0) {
    return "idle";
  }
  return `${deploy.updated} updated / ${deploy.busy} busy`;
}

function deployTitle(deploy: DeployStatus | null): string | undefined {
  if (!deploy) return undefined;
  const parts = [deployLabel(deploy)];
  if (deploy.target_revision) parts.push(`target ${deploy.target_revision.slice(0, 8)}`);
  if (deploy.state) parts.push(`state ${deploy.state}`);
  return parts.join(" \u00b7 ");
}

export function DeployBadge() {
  const [version, setVersion] = useState<string | null>(null);
  const [deploy, setDeploy] = useState<DeployStatus | null>(null);
  const [connected, setConnected] = useState(false);
  const wsRef = useRef<WebSocket | null>(null);
  // Incremented on every valid stream status. A REST response that started
  // before the newest one is discarded: it was read earlier and would otherwise
  // move the badge backwards while the socket stays open and polling is off.
  const streamGeneration = useRef(0);

  useEffect(() => {
    let disposed = false;

    const generation = streamGeneration.current;
    getAppInfo()
      .then((info) => {
        if (disposed || !info) return;
        setVersion(info.version);
        if (streamGeneration.current === generation) setDeploy(info.deploy);
      })
      .catch(() => undefined);

    return () => {
      disposed = true;
    };
  }, []);

  useEffect(() => {
    let disposed = false;
    let retryTimer: ReturnType<typeof setTimeout> | null = null;
    let reconnectAttempt = 0;

    const cachedToken = localStorage.getItem("auth_token");
    const params = new URLSearchParams();
    if (cachedToken && import.meta.env.DEV) {
      params.set("token", cachedToken);
    }
    const query = params.toString();
    const wsUrl = `${API_URL.replace(/^http/, "ws")}/ws/v1/watcher/deploy${query ? `?${query}` : ""}`;

    const scheduleReconnect = () => {
      if (disposed || retryTimer !== null) return;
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
        setConnected(true);
        const generation = streamGeneration.current;
        getAppInfo()
          .then((info) => {
            if (disposed || !info) return;
            setVersion(info.version);
            if (streamGeneration.current === generation) setDeploy(info.deploy);
          })
          .catch(() => undefined);
      };
      ws.onclose = (event) => {
        setConnected(false);
        if (PERMANENT_CLOSE_CODES.has(event.code)) return;
        scheduleReconnect();
      };
      ws.onerror = () => setConnected(false);
      ws.onmessage = (event) => {
        try {
          const envelope = JSON.parse(event.data);
          if (envelope?.type === "deploy" && envelope.data) {
            // A socket that only opens and closes (the logged-out 4001 path)
            // must keep backing off; only a delivered status proves it works.
            reconnectAttempt = 0;
            streamGeneration.current += 1;
            setDeploy(envelope.data as DeployStatus);
          }
        } catch {
          // A malformed frame is ignored; the REST fallback keeps the badge fresh.
        }
      };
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
  }, []);

  useEffect(() => {
    if (connected) return;
    let disposed = false;
    const timer = setInterval(() => {
      const generation = streamGeneration.current;
      getAppInfo()
        .then((info) => {
          if (disposed || !info) return;
          setVersion(info.version);
          if (streamGeneration.current === generation) setDeploy(info.deploy);
        })
        .catch(() => undefined);
    }, POLL_INTERVAL);
    return () => {
      disposed = true;
      clearInterval(timer);
    };
  }, [connected]);

  if (!version && !deploy) {
    return null;
  }

  const busy = deploy ? deploy.busy > 0 : false;
  const statusClass = busy ? "deploy-badge busy" : "deploy-badge idle";

  return (
    <div className={statusClass} title={deployTitle(deploy)}>
      {version && <span className="deploy-badge-version">v{version}</span>}
      {deploy && <span className="deploy-badge-status">{deployLabel(deploy)}</span>}
    </div>
  );
}
