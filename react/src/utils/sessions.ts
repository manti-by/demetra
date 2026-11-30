import type { FeedbackLoops, Session } from "../services/api";

export const sameFeedbackLoops = (
  left: FeedbackLoops | null | undefined,
  right: FeedbackLoops | null | undefined,
): boolean =>
  (left?.review ?? 0) === (right?.review ?? 0) &&
  (left?.test ?? 0) === (right?.test ?? 0);

export const sameSessions = (left: Session[], right: Session[]): boolean =>
  left.length === right.length &&
  left.every(
    (session, index) =>
      JSON.stringify(session) === JSON.stringify(right[index]),
  );
