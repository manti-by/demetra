import {
  lazy,
  Suspense,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { BrowserRouter, Routes, Route } from "react-router-dom";
import { AuthProvider, useAuth } from "./contexts/AuthContext";
import { ThemeProvider } from "./contexts/ThemeContext";
import { GitHubLoginButton } from "./components/GitHubLoginButton";
import { Header } from "./components/Header";
import { DeployBadge } from "./components/DeployBadge";
import { Loader } from "./components/Loader";
import { PasswordAuthForm } from "./components/PasswordAuthForm";
import {
  SessionArtifacts,
  type SessionArtifactsHandle,
} from "./components/SessionArtifacts";
import { UserSettings } from "./components/UserSettings";
import { SharedEnvSettings } from "./components/SharedEnvSettings";
import { SessionSidebar } from "./components/SessionSidebar";
import type { SessionStatusData } from "./components/LogConsole";
import { deleteSession, type Session } from "./services/api";
import { sameActiveSteps, sameFeedbackLoops, sameLabels } from "./utils/sessions";
import "./App.css";

const GitHubCallback = lazy(() =>
  import("./pages/GitHubCallback").then((m) => ({ default: m.GitHubCallback })),
);
const StyleGuide = lazy(() =>
  import("./pages/StyleGuide").then((m) => ({ default: m.StyleGuide })),
);
const ChatPage = lazy(() =>
  import("./pages/ChatPage").then((m) => ({ default: m.ChatPage })),
);
const NewChatPage = lazy(() =>
  import("./pages/NewChatPage").then((m) => ({ default: m.NewChatPage })),
);
const LogConsole = lazy(() =>
  import("./components/LogConsole").then((m) => ({ default: m.LogConsole })),
);
const ChatPanel = lazy(() =>
  import("./components/ChatPanel").then((m) => ({ default: m.ChatPanel })),
);

const LOGIN_TITLE = "Demetra";
const LOGIN_SUBTITLE =
  "AI-powered workflow orchestration for developers. Automate your development workflow with intelligent agents.";

function LoadingSpinner() {
  return <Loader fullScreen size={56} />;
}

function LoginView() {
  return (
    <div className="login-container">
      <h1 className="login-title">{LOGIN_TITLE}</h1>
      <p className="login-subtitle">{LOGIN_SUBTITLE}</p>
      <GitHubLoginButton />
      <PasswordAuthForm />
    </div>
  );
}

function AppContent() {
  const { user, loading, logout } = useAuth();
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [sharedEnvOpen, setSharedEnvOpen] = useState(false);
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [mobileView, setMobileView] = useState<"sessions" | "console">("sessions");
  const [showLogs, setShowLogs] = useState(false);
  const [sessionRefreshTrigger, setSessionRefreshTrigger] = useState(0);
  const [sessions, setSessions] = useState<Session[]>([]);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const artifactsRef = useRef<SessionArtifactsHandle>(null);

  const updateSessionStatus = useCallback(
    (taskId: string, data: SessionStatusData) => {
      setSessions((prev) => {
        const index = prev.findIndex((session) => session.task_id === taskId);
        if (index === -1) return prev;
        const current = prev[index];
        const updated: Session = {
          ...current,
          step: data.step,
          ...(data.name !== undefined ? { name: data.name } : {}),
          ...(data.is_research !== undefined ? { is_research: data.is_research } : {}),
          ...(data.feedback_loops !== undefined ? { feedback_loops: data.feedback_loops } : {}),
          ...(data.active_steps !== undefined ? { active_steps: data.active_steps } : {}),
          ...(data.labels !== undefined ? { labels: data.labels } : {}),
        };
        if (
          current.step === updated.step &&
          current.name === updated.name &&
          current.is_research === updated.is_research &&
          sameFeedbackLoops(current.feedback_loops, updated.feedback_loops) &&
          sameActiveSteps(current.active_steps, updated.active_steps) &&
          sameLabels(current.labels, updated.labels)
        ) {
          return prev;
        }
        const next = prev.slice();
        next[index] = updated;
        return next;
      });
    },
    [],
  );

  const selectedSession = useMemo(
    () => sessions.find((s) => s.task_id === selectedTaskId),
    [sessions, selectedTaskId],
  );

  const handleLogout = useCallback(async () => {
    await logout();
    window.location.reload();
  }, [logout]);

  const handleOpenSettings = useCallback(() => {
    setSettingsOpen(true);
  }, []);

  const handleCloseSettings = useCallback(() => {
    setSettingsOpen(false);
  }, []);

  const handleOpenSharedEnv = useCallback(() => {
    setSharedEnvOpen(true);
  }, []);

  const handleCloseSharedEnv = useCallback(() => {
    setSharedEnvOpen(false);
  }, []);

  const handleShowSessions = useCallback(() => {
    setMobileView("sessions");
  }, []);

  const handleOpenSessionLog = useCallback(() => {
    if (selectedTaskId) setMobileView("console");
  }, [selectedTaskId]);

  const handleToggleLogs = useCallback(() => {
    setShowLogs((value) => !value);
  }, []);

  const handleFlowStepClick = useCallback((step: string | null) => {
    if (step) artifactsRef.current?.openHistoryForStep(step);
  }, []);

  useEffect(() => {
    setShowLogs(false);
  }, [selectedTaskId]);

  const handleSelectSession = useCallback((taskId: string) => {
    setSelectedTaskId(taskId);
    setDeleteError(null);
  }, []);

  const handleOpenSession = useCallback(
    (taskId: string) => {
      handleSelectSession(taskId);
      setMobileView("console");
    },
    [handleSelectSession],
  );

  const handleDeleteSession = useCallback(async (taskId: string) => {
    setDeleteError(null);
    try {
      await deleteSession(taskId);
      setSelectedTaskId(null);
      setSessionRefreshTrigger((t) => t + 1);
    } catch (err) {
      setDeleteError(
        err instanceof Error ? err.message : "Failed to delete session",
      );
    }
  }, []);

  if (loading) {
    return <LoadingSpinner />;
  }

  return (
    <div className="app">
      <Header
        user={user}
        onLogout={handleLogout}
        onOpenSettings={handleOpenSettings}
        onOpenSharedEnv={handleOpenSharedEnv}
        onOpenSessionLog={selectedTaskId ? handleOpenSessionLog : undefined}
        onShowSessions={handleShowSessions}
      />
      {user ? (
        <main className="main-content">
          <div
            className={`main-content-body ${mobileView === "console" ? "show-console" : "show-sessions"}`}
          >
            <div className="sidebar-slot">
              <SessionSidebar
                onSelectSession={handleOpenSession}
                onAutoSelectSession={handleSelectSession}
                selectedTaskId={selectedTaskId}
                refreshTrigger={sessionRefreshTrigger}
                sessions={sessions}
                setSessions={setSessions}
              />
            </div>
            <div className="console-container">
              {deleteError && <div className="chat-error">{deleteError}</div>}
              <div className="console-toolbar">
                <button
                  className="console-toolbar-btn"
                  onClick={handleShowSessions}
                  aria-label="Back to sessions"
                >
                  Sessions
                  <span className="console-toolbar-count">{sessions.length}</span>
                </button>
              </div>
              <Suspense fallback={<Loader size={48} />}>
                {selectedTaskId && selectedSession?.kind === "chat" ? (
                  <ChatPanel
                    taskId={selectedTaskId}
                    showLogs={showLogs}
                    onShowLogsToggle={handleToggleLogs}
                    onDeleteSession={handleDeleteSession}
                    onSessionStatus={updateSessionStatus}
                    onFlowStepClick={handleFlowStepClick}
                  />
                ) : (
                  <LogConsole
                    taskId={selectedTaskId}
                    sessionName={selectedSession?.name ?? null}
                    step={selectedSession?.step ?? null}
                    isResearch={selectedSession?.is_research ?? false}
                    feedbackLoops={selectedSession?.feedback_loops ?? null}
                    activeSteps={selectedSession?.active_steps ?? null}
                    labels={selectedSession?.labels ?? null}
                    onDeleteSession={handleDeleteSession}
                    onSessionStatus={updateSessionStatus}
                    onFlowStepClick={handleFlowStepClick}
                  />
                )}
              </Suspense>
              <SessionArtifacts
                ref={artifactsRef}
                taskId={selectedTaskId}
                sessions={sessions}
              />
            </div>
          </div>
        </main>
      ) : (
        <LoginView />
      )}
      <UserSettings isOpen={settingsOpen} onClose={handleCloseSettings} />
      <SharedEnvSettings isOpen={sharedEnvOpen} onClose={handleCloseSharedEnv} />
      <DeployBadge />
    </div>
  );
}

function StyleGuideLayout() {
  const { user, loading, logout } = useAuth();
  const handleLogout = useCallback(async () => {
    await logout();
    window.location.reload();
  }, [logout]);

  if (loading) {
    return <LoadingSpinner />;
  }

  return (
    <div className="app">
      <Header user={user} onLogout={handleLogout} />
      <main className="main-content">
        <Suspense fallback={<Loader size={48} />}>
          <StyleGuide />
        </Suspense>
      </main>
    </div>
  );
}

function App() {
  return (
    <BrowserRouter>
      <ThemeProvider>
        <AuthProvider>
          <Routes>
            <Route path="/" element={<AppContent />} />
            <Route path="/styleguide" element={<StyleGuideLayout />} />
            <Route path="/github/callback" element={<GitHubCallback />} />
            <Route
              path="/chats/new"
              element={
                <Suspense fallback={<LoadingSpinner />}>
                  <NewChatPage />
                </Suspense>
              }
            />
            <Route
              path="/chats/:taskId"
              element={
                <Suspense fallback={<LoadingSpinner />}>
                  <ChatPage />
                </Suspense>
              }
            />
          </Routes>
        </AuthProvider>
      </ThemeProvider>
    </BrowserRouter>
  );
}

export default App;
