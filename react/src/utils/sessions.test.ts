import { describe, it, expect } from 'vitest';
import { sameFeedbackLoops, sameSessions } from './sessions';
import type { Session } from '../services/api';

const makeSession = (overrides: Partial<Session> = {}): Session => ({
  task_id: 'task-1',
  session_id: 'sess-1',
  name: 'Session',
  build_plan: null,
  posted_to_linear: false,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
  step: 'build',
  pr_link: null,
  linear_link: null,
  research_report: null,
  ...overrides,
});

describe('session equality helpers', () => {
  it('treats equal feedback-loop values in new objects as unchanged', () => {
    expect(
      sameFeedbackLoops({ review: 1, test: 2 }, { review: 1, test: 2 }),
    ).toBe(true);
    expect(
      sameFeedbackLoops({ review: 1, test: 2 }, { review: 2, test: 2 }),
    ).toBe(false);
  });

  it('treats refetched sessions with identical data as unchanged', () => {
    const previous = [
      makeSession({ feedback_loops: { review: 1, test: 0 } }),
    ];
    const fetched = [
      makeSession({ feedback_loops: { review: 1, test: 0 } }),
    ];

    expect(sameSessions(previous, fetched)).toBe(true);
  });

  it('detects a changed session in the refetched list', () => {
    expect(
      sameSessions([makeSession()], [makeSession({ step: 'completed' })]),
    ).toBe(false);
    expect(sameSessions([makeSession()], [])).toBe(false);
  });
});
