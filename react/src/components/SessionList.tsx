import {
  Fragment,
  useEffect,
  useState,
  useCallback,
  useMemo,
  useRef,
  memo,
} from "react";
import { getLiveSessionIds, getSessions, type Session } from "../services/api";
import {
  loadCollapsedSections,
  sameSessions,
  saveCollapsedSections,
  type SessionSection,
} from "../utils/sessions";
import { Loader } from "./Loader";

const POLL_INTERVAL = 60000;
const LIVE_POLL_INTERVAL = 5000;

const ACTIVE_WINDOW_MS = 14 * 24 * 60 * 60 * 1000;

const COMPLETED_STEPS = new Set(["completed", "researched"]);

interface SessionListProps {
  onSelectSession: (taskId: string) => void;
  onAutoSelectSession?: (taskId: string) => void;
  selectedTaskId: string | null;
  refreshTrigger?: number;
  sessions: Session[];
  setSessions: (sessions: Session[] | ((prev: Session[]) => Session[])) => void;
}

const formatDate = (dateStr: string, now: number): string => {
  const date = new Date(dateStr);
  const diff = now - date.getTime();
  const minutes = Math.floor(diff / 60000);
  const hours = Math.floor(diff / 3600000);
  const days = Math.floor(diff / 86400000);

  if (minutes < 1) return "Just now";
  if (minutes < 60) return `${minutes}m ago`;
  if (hours < 24) return `${hours}h ago`;
  return `${days}d ago`;
};

const isStaleSession = (session: Session, now: number): boolean => {
  const updatedAt = new Date(session.updated_at).getTime();
  if (Number.isNaN(updatedAt)) return false;
  return now - updatedAt >= ACTIVE_WINDOW_MS;
};

const sectionOf = (
  session: Session,
  now: number,
  liveTaskIds: Set<string>,
): SessionSection => {
  // A merged run is finished and shipped, so it leaves the list with the rest
  // of the backlog once it falls outside the active window.
  if (session.step === "merged") {
    return isStaleSession(session, now) ? "backlog" : "merged";
  }
  // Completed and researched runs stay in their own block at any age: they
  // are the finished work that was not merged.
  if (COMPLETED_STEPS.has(session.step ?? "")) return "completed";
  if (session.step === "failed") return "backlog";
  if (!liveTaskIds.has(session.task_id) && isStaleSession(session, now)) {
    return "backlog";
  }
  return "active";
};

const SectionChevron = () => (
  <svg
    className="session-section-chevron"
    width="12"
    height="12"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth="2"
    strokeLinecap="round"
    strokeLinejoin="round"
    aria-hidden="true"
  >
    <polyline points="9 18 15 12 9 6" />
  </svg>
);

const SessionItem = memo(
  ({
    session,
    isSelected,
    isLive,
    onSelect,
    now,
  }: {
    session: Session;
    isSelected: boolean;
    isLive: boolean;
    onSelect: (taskId: string) => void;
    now: number;
  }) => {
    const step = session.step || "initial";
    const isChat = session.kind === "chat";

    return (
      <button
        type="button"
        className={`session-item${isSelected ? " selected" : ""}${isLive ? " live" : ""}`}
        onClick={() => onSelect(session.task_id)}
        aria-label={`Select session ${session.name || session.session_id?.slice(0, 8)}`}
      >
        <div className="session-item-header">
          <div className="session-item-badges">
            <span
              className={`session-type ${isChat ? "chat" : "linear"}`}
              title={isChat ? "Chat" : "Linear"}
            >
              {isChat ? "C" : "L"}
            </span>
            <span
              className={`session-step ${step}`}
              title={isLive ? "Live — running" : undefined}
            >
              {step}
            </span>
          </div>
          <span className="session-time">{formatDate(session.created_at, now)}</span>
        </div>
        <div className="session-title">
          {session.name || session.session_id?.slice(0, 8)}
        </div>
        <div className="session-item-meta">
          {session.project_name && (
            <span className="session-project">{session.project_name}</span>
          )}
          {(session.tags ?? []).map((tag) => (
            <span key={tag} className="session-tag">
              {tag}
            </span>
          ))}
        </div>
      </button>
    );
  },
);

export function SessionList({
  onSelectSession,
  onAutoSelectSession,
  selectedTaskId,
  refreshTrigger,
  sessions,
  setSessions,
}: SessionListProps) {
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [activeTag, setActiveTag] = useState<string | null>(null);
  const [liveTaskIds, setLiveTaskIds] = useState<Set<string>>(new Set());
  const [collapsed, setCollapsed] =
    useState<Record<SessionSection, boolean>>(loadCollapsedSections);
  const [now, setNow] = useState(() => Date.now());
  const livePollSequence = useRef(0);

  const fetchSessions = useCallback(async () => {
    try {
      const data = await getSessions();
      setSessions((prev) => (sameSessions(prev, data) ? prev : data));
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to fetch sessions");
    } finally {
      setLoading(false);
    }
  }, [setSessions]);

  const fetchLiveSessions = useCallback(async () => {
    // Only the most recent poll may update the flag: a slow request that
    // resolves after a newer one would otherwise restore obsolete state.
    const sequence = ++livePollSequence.current;
    const isLatest = () => sequence === livePollSequence.current;
    try {
      const taskIds = await getLiveSessionIds();
      if (!isLatest()) return;
      setLiveTaskIds(new Set(taskIds));
    } catch {
      if (!isLatest()) return;
      // A failed live poll must not break the list; drop the flag instead of
      // showing a stale "live" badge.
      setLiveTaskIds(new Set());
    }
  }, []);

  useEffect(() => {
    setLoading(true);
    fetchSessions();
    const interval = setInterval(fetchSessions, POLL_INTERVAL);
    return () => clearInterval(interval);
  }, [fetchSessions, refreshTrigger]);

  useEffect(() => {
    fetchLiveSessions();
    const interval = setInterval(fetchLiveSessions, LIVE_POLL_INTERVAL);
    return () => clearInterval(interval);
  }, [fetchLiveSessions]);

  useEffect(() => {
    const interval = setInterval(() => setNow(Date.now()), POLL_INTERVAL);
    return () => clearInterval(interval);
  }, []);

  const handleAutoSelectSession = useCallback(
    onAutoSelectSession ?? onSelectSession,
    [onAutoSelectSession, onSelectSession],
  );

  useEffect(() => {
    if (sessions.length > 0 && !selectedTaskId) {
      const now = Date.now();
      const linearSessions = sessions.filter((session) => !session.chat_id);
      const firstActive = linearSessions.find(
        (session) => sectionOf(session, now, liveTaskIds) === "active",
      );
      const firstLinear = firstActive ?? linearSessions[0];
      if (firstLinear) handleAutoSelectSession(firstLinear.task_id);
    }
  }, [sessions, selectedTaskId, handleAutoSelectSession, liveTaskIds]);

  const toggleSection = useCallback((section: SessionSection) => {
    setCollapsed((previous) => {
      const next: Record<SessionSection, boolean> = {
        ...previous,
        [section]: !previous[section],
      };
      saveCollapsedSections(next);
      return next;
    });
  }, []);

  const tags = useMemo(() => {
    const found = new Set<string>();
    for (const session of sessions) {
      for (const tag of session.tags ?? []) found.add(tag);
    }
    return Array.from(found).sort((left, right) => left.localeCompare(right));
  }, [sessions]);

  const filteredSessions = useMemo(() => {
    const q = query.trim().toLowerCase();
    return sessions.filter((session) => {
      if (activeTag && !(session.tags ?? []).includes(activeTag)) return false;
      if (!q) return true;
      return [
        session.name,
        session.task_id,
        session.session_id,
        session.step,
        session.build_plan,
        session.project_name,
        ...(session.tags ?? []),
      ].some((value) => (value ?? "").toLowerCase().includes(q));
    });
  }, [sessions, query, activeTag]);

  const {
    activeSessions,
    completedSessions,
    mergedSessions,
    backlogSessions,
  } = useMemo(() => {
    const now = Date.now();
    const active: Session[] = [];
    const completed: Session[] = [];
    const merged: Session[] = [];
    const backlog: Session[] = [];
    for (const session of filteredSessions) {
      const section = sectionOf(session, now, liveTaskIds);
      if (section === "active") active.push(session);
      else if (section === "completed") completed.push(session);
      else if (section === "merged") merged.push(session);
      else backlog.push(session);
    }
    return {
      activeSessions: active,
      completedSessions: completed,
      mergedSessions: merged,
      backlogSessions: backlog,
    };
  }, [filteredSessions, liveTaskIds]);

  const isFiltering = query.trim() !== "" || activeTag !== null;

  const renderSection = (
    section: SessionSection,
    title: string,
    sectionSessions: Session[],
    emptyMessage?: string,
  ) => {
    // While a filter is active, reveal sections whose sessions match it even
    // when the saved preference says they are collapsed. The saved state is
    // left untouched, so clearing the filter restores the user's layout.
    const isCollapsed =
      collapsed[section] && !(isFiltering && sectionSessions.length > 0);
    return (
      <Fragment key={section}>
        <button
          type="button"
          className="session-section-header"
          aria-expanded={!isCollapsed}
          onClick={() => toggleSection(section)}
        >
          <span className="session-section-title">
            <SectionChevron />
            <span>{title}</span>
          </span>
          <span className="session-section-count">{sectionSessions.length}</span>
        </button>
        {!isCollapsed &&
          (sectionSessions.length === 0 && emptyMessage ? (
            <div className="session-section-empty">{emptyMessage}</div>
          ) : (
            sectionSessions.map((session) => (
              <SessionItem
                key={session.task_id}
                session={session}
                isSelected={selectedTaskId === session.task_id}
                isLive={liveTaskIds.has(session.task_id)}
                onSelect={onSelectSession}
                now={now}
              />
            ))
          ))}
      </Fragment>
    );
  };

  return (
    <div className="session-list-root">
      <div className="session-search">
        <input
          className="form-input session-search-input"
          type="search"
          placeholder="Search sessions..."
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      </div>
      {tags.length > 0 && (
        <div className="session-tag-filter">
          <button type="button"
            className={`session-tag-filter-btn${activeTag === null ? " active" : ""}`}
            onClick={() => setActiveTag(null)}
          >
            All
          </button>
          {tags.map((tag) => (
            <button type="button"
              key={tag}
              className={`session-tag-filter-btn${activeTag === tag ? " active" : ""}`}
              onClick={() =>
                setActiveTag((current) => (current === tag ? null : tag))
              }
            >
              {tag}
            </button>
          ))}
        </div>
      )}
      <div className="session-list">
        {loading && sessions.length === 0 ? (
          <Loader size={36} />
        ) : error ? (
          <div className="session-list-error">{error}</div>
        ) : sessions.length === 0 ? (
          <div className="session-list-empty">No sessions found</div>
        ) : filteredSessions.length === 0 ? (
          <div className="session-list-empty">No matching sessions</div>
        ) : (
          <>
            {renderSection("active", "Active", activeSessions, "No active sessions")}
            {renderSection("completed", "Completed", completedSessions)}
            {renderSection("merged", "Merged", mergedSessions)}
            {renderSection("backlog", "Backlog", backlogSessions)}
          </>
        )}
      </div>
    </div>
  );
}

export default SessionList;
