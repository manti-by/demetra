import type { FeedbackLoops, Session } from "../services/api";

export type SessionSection = "active" | "completed" | "merged" | "backlog";

export const SESSION_SECTIONS: SessionSection[] = [
  "active",
  "completed",
  "merged",
  "backlog",
];

export const DEFAULT_COLLAPSED_SECTIONS: Record<SessionSection, boolean> = {
  active: false,
  completed: true,
  merged: true,
  backlog: true,
};

const COLLAPSED_SECTIONS_STORAGE_KEY = "session-list-collapsed";

export const sameFeedbackLoops = (
  left: FeedbackLoops | null | undefined,
  right: FeedbackLoops | null | undefined,
): boolean =>
  (left?.review ?? 0) === (right?.review ?? 0) &&
  (left?.test ?? 0) === (right?.test ?? 0);

// The concurrently active agent steps, in publish order, so a session is only
// considered unchanged when the same agents still run.
export const sameActiveSteps = (
  left: string[] | null | undefined,
  right: string[] | null | undefined,
): boolean =>
  (left?.length ?? 0) === (right?.length ?? 0) &&
  (left ?? []).every((step, index) => step === (right ?? [])[index]);

// The flow labels a session carries. A FastTrack session runs only the plan and
// build agents, so its diagram has no test-plan or tests cells.
export const isFastTrack = (labels?: string[] | null): boolean =>
  (labels ?? []).some((label) => label.trim().toLowerCase() === "fasttrack");

export const sameLabels = (
  left: string[] | null | undefined,
  right: string[] | null | undefined,
): boolean =>
  (left?.length ?? 0) === (right?.length ?? 0) &&
  (left ?? []).every((label, index) => label === (right ?? [])[index]);

export const sameSessions = (left: Session[], right: Session[]): boolean =>
  left.length === right.length &&
  left.every(
    (session, index) =>
      JSON.stringify(session) === JSON.stringify(right[index]),
  );

export function loadCollapsedSections(): Record<SessionSection, boolean> {
  const collapsed = { ...DEFAULT_COLLAPSED_SECTIONS };
  if (typeof window === "undefined") return collapsed;
  try {
    const stored = localStorage.getItem(COLLAPSED_SECTIONS_STORAGE_KEY);
    if (!stored) return collapsed;
    const parsed: unknown = JSON.parse(stored);
    if (parsed === null || typeof parsed !== "object") return collapsed;
    for (const section of SESSION_SECTIONS) {
      const value = (parsed as Record<string, unknown>)[section];
      if (typeof value === "boolean") collapsed[section] = value;
    }
  } catch {
    // localStorage unavailable or the stored value is not valid JSON
  }
  return collapsed;
}

export function saveCollapsedSections(
  collapsed: Record<SessionSection, boolean>,
): void {
  try {
    localStorage.setItem(
      COLLAPSED_SECTIONS_STORAGE_KEY,
      JSON.stringify(collapsed),
    );
  } catch {
    // localStorage unavailable (private browsing, quota exceeded)
  }
}
