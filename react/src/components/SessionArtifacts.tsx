import { useState, useEffect, useCallback, useMemo, memo, useRef, forwardRef, useImperativeHandle } from 'react';
import { getSessionHistory, type Session, type SessionHistoryResponse } from '../services/api';
import { MarkdownContent } from './MarkdownContent';
import { SessionHistory } from './SessionHistory';

const FORBIDDEN_RENDER_TAGS = ['img', 'style', 'video', 'audio', 'source', 'track', 'picture', 'iframe', 'object', 'embed', 'link'];

const EMPTY_TOKEN_TOTALS = { length: 0, input_tokens: 0, output_tokens: 0, reasoning_tokens: 0, cache_read_tokens: 0, cache_write_tokens: 0, cost: 0 };
interface SessionArtifactsProps {
  taskId: string | null;
  sessions: Session[];
}

export interface SessionArtifactsHandle {
  openHistoryForStep: (step: string) => void;
}

const CloseIcon = () => (
  <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
    <line x1="18" y1="6" x2="6" y2="18" />
    <line x1="6" y1="6" x2="18" y2="18" />
  </svg>
);

function SessionArtifactsInner(
  { taskId, sessions }: SessionArtifactsProps,
  ref: React.Ref<SessionArtifactsHandle>,
) {
  const session = useMemo(
    () => sessions.find((s) => s.task_id === taskId) ?? null,
    [sessions, taskId],
  );
  const [modalOpen, setModalOpen] = useState(false);
  const [isRendered, setIsRendered] = useState(true);
  const [researchModalOpen, setResearchModalOpen] = useState(false);
  const [researchIsRendered, setResearchIsRendered] = useState(true);
  const [testModalOpen, setTestModalOpen] = useState(false);
  const [testIsRendered, setTestIsRendered] = useState(true);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyError, setHistoryError] = useState<string | null>(null);
  const [historyData, setHistoryData] = useState<SessionHistoryResponse | null>(null);
  const [historyFocusStep, setHistoryFocusStep] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const historyAbortRef = useRef<AbortController | null>(null);
  const copyResetRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const copyTokenRef = useRef(0);

  const openModal = useCallback(() => {
    setIsRendered(true);
    setModalOpen(true);
  }, []);
  const closeModal = useCallback(() => {
    setModalOpen(false);
    copyTokenRef.current += 1;
    setCopied(false);
    if (copyResetRef.current) {
      clearTimeout(copyResetRef.current);
      copyResetRef.current = null;
    }
  }, []);

  const handleCopy = useCallback(async () => {
    if (!session?.build_plan) return;
    if (typeof navigator === 'undefined' || !navigator.clipboard?.writeText) return;

    const token = copyTokenRef.current;

    try {
      await navigator.clipboard.writeText(session.build_plan);
    } catch {
      return;
    }

    if (token !== copyTokenRef.current) return;

    setCopied(true);
    if (copyResetRef.current) clearTimeout(copyResetRef.current);
    copyResetRef.current = setTimeout(() => {
      setCopied(false);
      copyResetRef.current = null;
    }, 1500);
  }, [session]);

  const openResearchModal = useCallback(() => {
    setResearchIsRendered(true);
    setResearchModalOpen(true);
  }, []);
  const closeResearchModal = useCallback(() => setResearchModalOpen(false), []);

  const openTestModal = useCallback(() => {
    setTestIsRendered(true);
    setTestModalOpen(true);
  }, []);
  const closeTestModal = useCallback(() => setTestModalOpen(false), []);

  useEffect(() => {
    setTestModalOpen(false);
    setHistoryOpen(false);
    setHistoryFocusStep(null);
    setHistoryData(null);
    setHistoryLoading(false);
    setHistoryError(null);

    historyAbortRef.current?.abort();
    historyAbortRef.current = new AbortController();

    return () => {
      historyAbortRef.current?.abort();
      historyAbortRef.current = null;
    };
  }, [taskId]);

  useEffect(() => {
    if (!session?.test_plan) setTestModalOpen(false);
  }, [session?.test_plan]);

  useEffect(() => () => {
    if (copyResetRef.current) clearTimeout(copyResetRef.current);
  }, []);

  const openHistory = useCallback(async (step?: string) => {
    if (!taskId) return;
    setHistoryFocusStep(step ?? null);
    setHistoryOpen(true);
    setHistoryLoading(true);
    setHistoryError(null);

    const controller = historyAbortRef.current;
    if (!controller) return;
    const signal = controller.signal;

    try {
      const data = await getSessionHistory(taskId, signal);
      if (signal.aborted) return;
      setHistoryData(data);
    } catch {
      if (signal.aborted) return;
      setHistoryError('Failed to load session history');
    } finally {
      if (!signal.aborted) {
        setHistoryLoading(false);
      }
    }
  }, [taskId]);

  const closeHistory = useCallback(() => {
    setHistoryOpen(false);
  }, []);

  useImperativeHandle(
    ref,
    () => ({
      openHistoryForStep: (step: string): boolean => {
        void openHistory(step);
        return true;
      },
    }),
    [openHistory],
  );

  if (!session) {
    return <div className="session-artifacts" />;
  }

  const hasPrLink = !!session.pr_link;
  const hasBuildPlan = !!session.build_plan;
  const hasTestPlan = !!session.test_plan;
  const hasResearchReport = !!session.research_report;
  const hasLinearLink = !!session.linear_link;
  const hasHistory = session.has_history ?? !!session.session_id;

  if (!hasPrLink && !hasBuildPlan && !hasTestPlan && !hasResearchReport && !hasLinearLink && !hasHistory) {
    return <div className="session-artifacts" />;
  }

  return (
    <div className="session-artifacts">
      {hasLinearLink && (
        <a
          className="session-artifacts-link"
          href={session.linear_link!}
          target="_blank"
          rel="noopener noreferrer"
        >
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <rect x="2" y="3" width="20" height="14" rx="2" ry="2" />
            <line x1="8" y1="21" x2="16" y2="21" />
            <line x1="12" y1="17" x2="12" y2="21" />
          </svg>
          View Linear Issue
        </a>
      )}
      {hasPrLink && (
        <a
          className="session-artifacts-link"
          href={session.pr_link!}
          target="_blank"
          rel="noopener noreferrer"
        >
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71" />
            <path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71" />
          </svg>
          View Pull Request
        </a>
      )}
      {hasBuildPlan && (
        <a className="session-artifacts-link" href="#" onClick={(e) => { e.preventDefault(); openModal(); }}>
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
            <polyline points="14 2 14 8 20 8" />
            <line x1="16" y1="13" x2="8" y2="13" />
            <line x1="16" y1="17" x2="8" y2="17" />
            <polyline points="10 9 9 9 8 9" />
          </svg>
          View Build Plan
        </a>
      )}
      {hasResearchReport && (
        <a className="session-artifacts-link" href="#" onClick={(e) => { e.preventDefault(); openResearchModal(); }}>
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <circle cx="11" cy="11" r="8" />
            <line x1="21" y1="21" x2="16.65" y2="16.65" />
          </svg>
          View Research Report
        </a>
      )}
      {hasTestPlan && (
        <a className="session-artifacts-link" href="#" onClick={(e) => { e.preventDefault(); openTestModal(); }}>
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <path d="M9 11l3 3L22 4" />
            <path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11" />
          </svg>
          View Test Plan
        </a>
      )}
      {hasHistory && (
        <a className="session-artifacts-link" href="#" onClick={(e) => { e.preventDefault(); openHistory(); }}>
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <circle cx="12" cy="12" r="10" />
            <polyline points="12 6 12 12 16 14" />
          </svg>
          View History
        </a>
      )}
      {modalOpen && hasBuildPlan && (
        <div className="modal-overlay" onClick={closeModal}>
          <div className="modal-content build-plan-modal" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <h2>Build Plan</h2>
              <button className="modal-close" onClick={closeModal} aria-label="Close">
                <CloseIcon />
              </button>
            </div>
            <div className="modal-body">
              {!isRendered ? (
                <pre className="build-plan-text">{session.build_plan}</pre>
              ) : (
                <MarkdownContent content={session.build_plan!} className="rendered-content" />
              )}
            </div>
            <div className="modal-footer">
              <button className="modal-btn" onClick={() => setIsRendered(!isRendered)}>
                {isRendered ? 'Show Markdown' : 'Show Rendered'}
              </button>
              <button className="modal-btn" type="button" onClick={handleCopy}>
                {copied ? 'Copied!' : 'Copy'}
              </button>
            </div>
        </div>
        </div>
      )}
      {researchModalOpen && hasResearchReport && (
        <div className="modal-overlay" onClick={closeResearchModal}>
          <div className="modal-content research-plan-modal" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <h2>Research Report</h2>
              <button className="modal-close" onClick={closeResearchModal} aria-label="Close">
                <CloseIcon />
              </button>
            </div>
            <div className="modal-body">
              {!researchIsRendered ? (
                <pre className="build-plan-text">{session.research_report}</pre>
              ) : (
                <MarkdownContent content={session.research_report!} className="rendered-content" forbidTags={FORBIDDEN_RENDER_TAGS} />
              )}
            </div>
            <div className="modal-footer">
              <button className="modal-btn" onClick={() => setResearchIsRendered(!researchIsRendered)}>
                {researchIsRendered ? 'Show Markdown' : 'Show Rendered'}
              </button>
            </div>
        </div>
        </div>
      )}
      {testModalOpen && hasTestPlan && (
        <div className="modal-overlay" onClick={closeTestModal}>
          <div className="modal-content research-plan-modal" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <h2>Test Plan</h2>
              <button className="modal-close" onClick={closeTestModal} aria-label="Close">
                <CloseIcon />
              </button>
            </div>
            <div className="modal-body">
              {!testIsRendered ? (
                <pre className="build-plan-text">{session.test_plan}</pre>
              ) : (
                <MarkdownContent content={session.test_plan!} className="rendered-content" forbidTags={FORBIDDEN_RENDER_TAGS} />
              )}
            </div>
            <div className="modal-footer">
              <button className="modal-btn" onClick={() => setTestIsRendered(!testIsRendered)}>
                {testIsRendered ? 'Show Markdown' : 'Show Rendered'}
              </button>
            </div>
        </div>
        </div>
      )}
      <SessionHistory
        entries={historyData?.history ?? []}
        total={historyData?.total ?? EMPTY_TOKEN_TOTALS}
        toolUsage={historyData?.tool_usage ?? []}
        isOpen={historyOpen}
        onClose={closeHistory}
        isLoading={historyLoading}
        error={historyError}
        focusStep={historyFocusStep}
      />
    </div>
  );
}

export const SessionArtifacts = memo(forwardRef(SessionArtifactsInner));
export default SessionArtifacts;
