import { beforeEach, describe, it, expect, vi } from 'vitest';
import {
  loadCollapsedSections,
  sameFeedbackLoops,
  sameSessions,
  saveCollapsedSections,
} from './sessions';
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

describe('collapsed section persistence', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it('starts with only Active expanded', () => {
    expect(loadCollapsedSections()).toEqual({
      active: false,
      completed: true,
      merged: true,
      backlog: true,
    });
  });

  it('round-trips the collapsed state through storage', () => {
    const collapsed = {
      active: true,
      completed: false,
      merged: true,
      backlog: false,
    };

    saveCollapsedSections(collapsed);

    expect(loadCollapsedSections()).toEqual(collapsed);
  });

  it('falls back to the defaults when the stored value is not valid JSON', () => {
    saveCollapsedSections({
      active: false,
      completed: true,
      merged: true,
      backlog: true,
    });
    const key = localStorage.key(0);
    expect(key).not.toBeNull();
    localStorage.setItem(key as string, 'not-json');

    expect(loadCollapsedSections()).toEqual({
      active: false,
      completed: true,
      merged: true,
      backlog: true,
    });
  });

  it('falls back to the defaults when storage throws', () => {
    const getItem = vi
      .spyOn(Storage.prototype, 'getItem')
      .mockImplementation(() => {
        throw new Error('storage blocked');
      });
    const setItem = vi
      .spyOn(Storage.prototype, 'setItem')
      .mockImplementation(() => {
        throw new Error('storage blocked');
      });
    try {
      expect(loadCollapsedSections()).toEqual({
        active: false,
        completed: true,
        merged: true,
        backlog: true,
      });
      expect(() =>
        saveCollapsedSections({
          active: true,
          completed: true,
          merged: true,
          backlog: true,
        }),
      ).not.toThrow();
    } finally {
      getItem.mockRestore();
      setItem.mockRestore();
    }
  });
});
