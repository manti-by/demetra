import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import {
  SessionStateFlow,
  BUILD_FLOW,
  BUILD_FEEDBACK,
  RESEARCH_FLOW,
  loopPath,
  verticalLoopPath,
  historyStepForNode,
  loopTrigger,
  resolveLoopState,
  resolveNodeStates,
} from './SessionStateFlow';

interface NodeView {
  label: string | null;
  state: string | null;
}

function nodeStates(container: HTMLElement): NodeView[] {
  return Array.from(container.querySelectorAll('.session-flow-node')).map((el) => ({
    label: el.textContent,
    state: el.getAttribute('data-state'),
  }));
}

describe('resolveNodeStates', () => {
  it('marks earlier nodes done, the matching node active and later nodes upcoming', () => {
    expect(resolveNodeStates(BUILD_FLOW, 'validate')).toEqual([
      'done',
      'done',
      'done',
      'done',
      'active',
      'upcoming',
      'upcoming',
      'upcoming',
      'upcoming',
    ]);
  });

  it('marks only the draft node active for a draft chat', () => {
    expect(resolveNodeStates(BUILD_FLOW, 'draft')).toEqual([
      'active',
      'upcoming',
      'upcoming',
      'upcoming',
      'upcoming',
      'upcoming',
      'upcoming',
      'upcoming',
      'upcoming',
    ]);
  });

  it('leaves every node upcoming when the step is unknown', () => {
    expect(resolveNodeStates(BUILD_FLOW, 'failed')).toEqual([
      'upcoming',
      'upcoming',
      'upcoming',
      'upcoming',
      'upcoming',
      'upcoming',
      'upcoming',
      'upcoming',
      'upcoming',
    ]);
  });

  it('leaves every node upcoming when no step is set', () => {
    expect(resolveNodeStates(RESEARCH_FLOW, null)).toEqual([
      'upcoming',
      'upcoming',
      'upcoming',
    ]);
  });

  it('marks the whole research flow done on the terminal researched step', () => {
    expect(resolveNodeStates(RESEARCH_FLOW, 'researched')).toEqual(['done', 'done', 'done']);
  });

  it('leaves the research ticket awaiting its report when the step matches no research stage', () => {
    expect(resolveNodeStates(RESEARCH_FLOW, 'awaiting_input')).toEqual([
      'upcoming',
      'upcoming',
      'upcoming',
    ]);
  });

  it('marks the whole build flow done once the session is completed', () => {
    expect(resolveNodeStates(BUILD_FLOW, 'completed')).toEqual([
      'done',
      'done',
      'done',
      'done',
      'done',
      'done',
      'done',
      'done',
      'done',
    ]);
  });

  it('marks the whole build flow done once the session is merged', () => {
    expect(resolveNodeStates(BUILD_FLOW, 'merged')).toEqual([
      'done',
      'done',
      'done',
      'done',
      'done',
      'done',
      'done',
      'done',
      'done',
    ]);
  });
});

describe('loopTrigger', () => {
  it('detects the review loop when build follows review', () => {
    expect(loopTrigger('review', 'build')).toBe('review');
  });

  it('detects the lint loop when build follows lint or test', () => {
    expect(loopTrigger('lint', 'build')).toBe('test');
    expect(loopTrigger('test', 'build')).toBe('test');
  });

  it('stays inactive outside a build step and for any other previous step', () => {
    expect(loopTrigger('validate', 'review')).toBeNull();
    expect(loopTrigger('build', 'validate')).toBeNull();
    expect(loopTrigger('plan', 'build')).toBeNull();
    expect(loopTrigger(null, 'build')).toBeNull();
  });
});

describe('resolveLoopState', () => {
  it('stays pending until the loop has been taken', () => {
    expect(resolveLoopState(false, false)).toBe('pending');
    expect(resolveLoopState(false, true)).toBe('pending');
  });

  it('blinks while the workflow is still running', () => {
    expect(resolveLoopState(true, false)).toBe('active');
  });

  it('is bright and still once the workflow finished', () => {
    expect(resolveLoopState(true, true)).toBe('passed');
  });
});

describe('BUILD_FEEDBACK', () => {
  it('returns both loops to the build node', () => {
    expect(BUILD_FEEDBACK.map((feedback) => [feedback.from, feedback.to])).toEqual([
      ['review', 'build'],
      ['test', 'build'],
    ]);
  });

  it('nests the review bracket on the shallower lane', () => {
    const lanes = Object.fromEntries(BUILD_FEEDBACK.map((feedback) => [feedback.key, feedback.lane]));

    expect(lanes.review).toBeLessThan(lanes.test);
  });
});

describe('loopPath', () => {
  it('draws a square bracket dropping from the source and rising into the target with an arrowhead', () => {
    const { bracket, head } = loopPath(240, 80, 1);

    expect(bracket).toBe('M 240 2 V 17 Q 240 24 233 24 H 87 Q 80 24 80 17 V 10');
    expect(head).toBe('M 74.5 10 L 80 3 L 85.5 10');
  });

  it('deepens the bracket for nested lanes', () => {
    expect(loopPath(240, 80, 2).bracket).toContain('Q 240 48 233 48');
  });

  it('never turns corners wider than the span between the nodes', () => {
    expect(loopPath(10, 9, 1).bracket).toBe('M 10 2 V 23.5 Q 10 24 9.5 24 H 9.5 Q 9 24 9 23.5 V 10');
  });
});

describe('verticalLoopPath', () => {
  it('draws a bracket to the right of the column and back into the target node', () => {
    const { bracket, head } = verticalLoopPath(240, 80, 1);

    expect(bracket).toBe('M 2 240 H 11 Q 18 240 18 233 V 87 Q 18 80 11 80 H 10');
    expect(head).toBe('M 10 74.5 L 3 80 L 10 85.5');
  });

  it('nests deeper brackets further from the nodes', () => {
    expect(verticalLoopPath(240, 80, 2).bracket).toContain('Q 36 240');
  });
});

describe('historyStepForNode', () => {
  const github = BUILD_FLOW.find((node) => node.key === 'github')!;

  it('uses the reached step while a node is active', () => {
    expect(historyStepForNode(github, 'active', 'wiki')).toBe('wiki');
    expect(historyStepForNode(github, 'active', 'push')).toBe('push');
  });

  it('uses the last step once the node is done', () => {
    expect(historyStepForNode(github, 'done', 'completed')).toBe('completed');
  });

  it('uses the merged step once a merged session ends the node', () => {
    expect(historyStepForNode(github, 'done', 'merged')).toBe('merged');
  });

  it('excludes awaiting_input from alias steps', () => {
    const plan = BUILD_FLOW.find((node) => node.key === 'plan')!;
    expect(historyStepForNode(plan, 'active', 'awaiting_input')).toBe('plan');
  });
});

describe('chat workflow label', () => {
  it('labels the setup node Setup for a chat workflow', () => {
    const { container } = render(<SessionStateFlow step="build" isChat />);

    const labels = nodeStates(container).map((node) => node.label);
    expect(labels).toContain('Setup');
    expect(labels).not.toContain('Linear');
    expect(container.querySelector('[data-node="linear"]')?.textContent).toBe(
      'Setup',
    );
    expect(screen.getByLabelText('History for Setup')).toBeInTheDocument();
  });

  it('keeps the Linear label for a Linear build workflow', () => {
    const { container } = render(<SessionStateFlow step="build" />);

    const labels = nodeStates(container).map((node) => node.label);
    expect(labels).toContain('Linear');
    expect(labels).not.toContain('Setup');
  });

  it('keeps the Linear label for the research chain', () => {
    const { container } = render(<SessionStateFlow step="research" isResearch />);

    expect(nodeStates(container).map((node) => node.label)).toEqual([
      'Linear',
      'Research',
      'In Review',
    ]);
  });

  it('keeps the initial step mapped to the setup node after the rename', () => {
    const onStepClick = vi.fn();
    const { container } = render(
      <SessionStateFlow step="initial" isChat onStepClick={onStepClick} />,
    );

    const nodes = nodeStates(container);
    const setupIndex = nodes.findIndex((node) => node.label === 'Setup');
    expect(setupIndex).toBeGreaterThanOrEqual(0);
    expect(nodes[setupIndex].state).toBe('active');
    expect(
      nodes.slice(setupIndex + 1).every((node) => node.state === 'upcoming'),
    ).toBe(true);

    const setupNode = container.querySelector('[data-node="linear"]');
    expect(setupNode).toHaveAttribute('data-state', 'active');
    fireEvent.click(setupNode!);
    expect(onStepClick).toHaveBeenCalledWith('initial');

    const linearNode = BUILD_FLOW.find((node) => node.key === 'linear')!;
    expect(historyStepForNode(linearNode, 'done', 'initial')).toBe('initial');
  });
});

describe('SessionStateFlow click', () => {
  it('passes the latest reached step of the clicked node', () => {
    const onStepClick = vi.fn();
    const { container } = render(
      <SessionStateFlow step="build" onStepClick={onStepClick} />,
    );

    fireEvent.click(container.querySelector('[data-node="plan"]')!);
    expect(onStepClick).toHaveBeenCalledWith('plan');
  });

  it('uses the session progress for multi-step nodes', () => {
    const onStepClick = vi.fn();
    const { container } = render(
      <SessionStateFlow step="push" onStepClick={onStepClick} />,
    );

    fireEvent.click(container.querySelector('[data-node="github"]')!);
    expect(onStepClick).toHaveBeenCalledWith('push');
  });

  it('renders nodes as buttons with history labels', () => {
    const { container } = render(<SessionStateFlow step="build" />);

    expect(container.querySelector('[data-node="build"]')).toBeInstanceOf(HTMLButtonElement);
    expect(screen.getByLabelText('History for Build')).toBeInTheDocument();
  });
});

describe('SessionStateFlow', () => {
  it('renders the research chain with the research node active and no feedback loops', () => {
    const { container } = render(<SessionStateFlow step="research" isResearch />);

    expect(nodeStates(container)).toEqual([
      { label: 'Linear', state: 'done' },
      { label: 'Research', state: 'active' },
      { label: 'In Review', state: 'upcoming' },
    ]);
    expect(container.querySelector('.session-flow-loops')).toBeNull();
    expect(screen.queryByLabelText('Feedback from review')).not.toBeInTheDocument();
  });

  it('completes the research chain once the report moved the ticket to In Review', () => {
    const { container } = render(<SessionStateFlow step="researched" isResearch />);

    expect(nodeStates(container)).toEqual([
      { label: 'Linear', state: 'done' },
      { label: 'Research', state: 'done' },
      { label: 'In Review', state: 'done' },
    ]);
  });

  it('renders the build chain with the active step and later steps greyed', () => {
    const { container } = render(<SessionStateFlow step="validate" />);

    expect(nodeStates(container)).toEqual([
      { label: 'Draft', state: 'done' },
      { label: 'Linear', state: 'done' },
      { label: 'Plan', state: 'done' },
      { label: 'Build', state: 'done' },
      { label: 'Validate', state: 'active' },
      { label: 'Review', state: 'upcoming' },
      { label: 'Lint', state: 'upcoming' },
      { label: 'Test', state: 'upcoming' },
      { label: 'GitHub', state: 'upcoming' },
    ]);
  });

  it('labels the entry node Setup for a chat workflow', () => {
    const { container } = render(<SessionStateFlow step="initial" isChat />);

    expect(nodeStates(container)).toEqual([
      { label: 'Draft', state: 'done' },
      { label: 'Setup', state: 'active' },
      { label: 'Plan', state: 'upcoming' },
      { label: 'Build', state: 'upcoming' },
      { label: 'Validate', state: 'upcoming' },
      { label: 'Review', state: 'upcoming' },
      { label: 'Lint', state: 'upcoming' },
      { label: 'Test', state: 'upcoming' },
      { label: 'GitHub', state: 'upcoming' },
    ]);
    expect(screen.getByLabelText('History for Setup')).toBeInTheDocument();
    expect(screen.queryByLabelText('History for Linear')).not.toBeInTheDocument();
    expect(container.querySelector('.session-flow-status')?.textContent).toBe(
      'Current step: Setup',
    );
  });

  it('labels the research entry node Setup for a chat workflow', () => {
    const { container } = render(<SessionStateFlow step="research" isResearch isChat />);

    expect(nodeStates(container)).toEqual([
      { label: 'Setup', state: 'done' },
      { label: 'Research', state: 'active' },
      { label: 'In Review', state: 'upcoming' },
    ]);
  });

  it('keeps the entry node Linear for a ticket workflow', () => {
    render(<SessionStateFlow step="initial" />);

    expect(screen.getByLabelText('History for Linear')).toBeInTheDocument();
    expect(screen.queryByLabelText('History for Setup')).not.toBeInTheDocument();
  });

  it('maps awaiting_input to the plan node in the build chain', () => {
    const { container } = render(<SessionStateFlow step="awaiting_input" />);

    expect(nodeStates(container)).toEqual([
      { label: 'Draft', state: 'done' },
      { label: 'Linear', state: 'done' },
      { label: 'Plan', state: 'active' },
      { label: 'Build', state: 'upcoming' },
      { label: 'Validate', state: 'upcoming' },
      { label: 'Review', state: 'upcoming' },
      { label: 'Lint', state: 'upcoming' },
      { label: 'Test', state: 'upcoming' },
      { label: 'GitHub', state: 'upcoming' },
    ]);
  });

  it('activates the github node for the wiki and push steps', () => {
    const { container } = render(<SessionStateFlow step="wiki" />);

    expect(nodeStates(container)).toEqual([
      { label: 'Draft', state: 'done' },
      { label: 'Linear', state: 'done' },
      { label: 'Plan', state: 'done' },
      { label: 'Build', state: 'done' },
      { label: 'Validate', state: 'done' },
      { label: 'Review', state: 'done' },
      { label: 'Lint', state: 'done' },
      { label: 'Test', state: 'done' },
      { label: 'GitHub', state: 'active' },
    ]);
  });

  it('activates the github node for the merge and rebase runs', () => {
    const labels: Array<[string, string]> = [
      ['merge', 'Merge'],
      ['rebase', 'Rebase'],
    ];

    for (const [step, label] of labels) {
      const { container } = render(<SessionStateFlow step={step} />);

      expect(nodeStates(container)).toEqual([
        { label: 'Draft', state: 'done' },
        { label: 'Linear', state: 'done' },
        { label: 'Plan', state: 'done' },
        { label: 'Build', state: 'done' },
        { label: 'Validate', state: 'done' },
        { label: 'Review', state: 'done' },
        { label: 'Lint', state: 'done' },
        { label: 'Test', state: 'done' },
        { label: 'GitHub', state: 'active' },
      ]);
      expect(
        container.querySelector('.session-flow-status')?.textContent,
      ).toBe(`Current step: ${label}`);
    }
  });

  it('completes the github node without blinking once the session is completed', () => {
    const { container } = render(<SessionStateFlow step="completed" />);

    expect(nodeStates(container)).toEqual([
      { label: 'Draft', state: 'done' },
      { label: 'Linear', state: 'done' },
      { label: 'Plan', state: 'done' },
      { label: 'Build', state: 'done' },
      { label: 'Validate', state: 'done' },
      { label: 'Review', state: 'done' },
      { label: 'Lint', state: 'done' },
      { label: 'Test', state: 'done' },
      { label: 'GitHub', state: 'done' },
    ]);
    expect(container.querySelector('.session-flow-node.active')).toBeNull();
  });

  it('renders the draft node active for a draft chat', () => {
    const { container } = render(<SessionStateFlow step="draft" />);

    expect(nodeStates(container)).toEqual([
      { label: 'Draft', state: 'active' },
      { label: 'Linear', state: 'upcoming' },
      { label: 'Plan', state: 'upcoming' },
      { label: 'Build', state: 'upcoming' },
      { label: 'Validate', state: 'upcoming' },
      { label: 'Review', state: 'upcoming' },
      { label: 'Lint', state: 'upcoming' },
      { label: 'Test', state: 'upcoming' },
      { label: 'GitHub', state: 'upcoming' },
    ]);
  });

  it('leaves every node greyed when the step is failed', () => {
    const { container } = render(<SessionStateFlow step="failed" />);

    expect(nodeStates(container).every((node) => node.state === 'upcoming')).toBe(true);
  });

  it('announces the active step in a polite status region', () => {
    const { rerender } = render(<SessionStateFlow step="research" isResearch />);
    const status = screen.getByRole('status');

    expect(status).toHaveAttribute('aria-live', 'polite');
    expect(status).toHaveTextContent('Current step: Research');

    rerender(<SessionStateFlow step="validate" />);
    expect(status).toHaveTextContent('Current step: Validate');
  });

  it('announces nothing while the step matches no node', () => {
    render(<SessionStateFlow step="failed" />);

    expect(screen.getByRole('status')).toHaveTextContent('');
  });

  it('draws both feedback brackets dashed before any loop is taken', () => {
    render(<SessionStateFlow step="build" />);

    expect(screen.getByLabelText('Feedback from review')).toHaveAttribute('data-state', 'pending');
    expect(screen.getByLabelText('Feedback from lint and test')).toHaveAttribute('data-state', 'pending');
  });

  it('lights the review bracket while the build step follows review', () => {
    const { rerender } = render(<SessionStateFlow step="review" />);
    expect(screen.getByLabelText('Feedback from review')).toHaveAttribute('data-state', 'pending');

    rerender(<SessionStateFlow step="build" />);
    expect(screen.getByLabelText('Feedback from review')).toHaveAttribute('data-state', 'active');
    expect(screen.getByLabelText('Feedback from lint and test')).toHaveAttribute('data-state', 'pending');
  });

  it('lights the lint bracket while the build step follows lint or test', () => {
    const { rerender } = render(<SessionStateFlow step="lint" />);
    rerender(<SessionStateFlow step="test" />);
    rerender(<SessionStateFlow step="build" />);

    expect(screen.getByLabelText('Feedback from lint and test')).toHaveAttribute('data-state', 'active');
    expect(screen.getByLabelText('Feedback from review')).toHaveAttribute('data-state', 'pending');
  });

  it('keeps a taken bracket lit across re-renders with an unchanged step', () => {
    const { rerender } = render(<SessionStateFlow step="review" />);

    rerender(<SessionStateFlow step="build" />);
    rerender(<SessionStateFlow step="build" />);
    rerender(<SessionStateFlow step="build" />);

    expect(screen.getByLabelText('Feedback from review')).toHaveAttribute('data-state', 'active');
  });

  it('shows both brackets bright and still once the session is completed', () => {
    const { rerender } = render(<SessionStateFlow step="review" />);
    rerender(<SessionStateFlow step="build" />);
    rerender(<SessionStateFlow step="test" />);
    rerender(<SessionStateFlow step="build" />);
    rerender(<SessionStateFlow step="completed" />);

    expect(screen.getByLabelText('Feedback from review')).toHaveAttribute('data-state', 'passed');
    expect(screen.getByLabelText('Feedback from lint and test')).toHaveAttribute('data-state', 'passed');
  });

  it('restores taken loops from history counts after a reload', () => {
    render(<SessionStateFlow step="completed" feedbackLoops={{ review: 2, test: 1 }} />);

    expect(screen.getByLabelText('Feedback from review')).toHaveAttribute('data-state', 'passed');
    expect(screen.getByLabelText('Feedback from lint and test')).toHaveAttribute('data-state', 'passed');
  });

  it('stops the loop animation once the session is merged', () => {
    render(<SessionStateFlow step="merged" feedbackLoops={{ review: 2, test: 1 }} />);

    expect(screen.getByLabelText('Feedback from review')).toHaveAttribute('data-state', 'passed');
    expect(screen.getByLabelText('Feedback from lint and test')).toHaveAttribute('data-state', 'passed');
  });

  it('blinks a persisted loop while the workflow is still running', () => {
    render(<SessionStateFlow step="validate" feedbackLoops={{ review: 1, test: 0 }} />);

    expect(screen.getByLabelText('Feedback from review')).toHaveAttribute('data-state', 'active');
    expect(screen.getByLabelText('Feedback from lint and test')).toHaveAttribute('data-state', 'pending');
  });

  it('stops the loop animation while awaiting input', () => {
    render(<SessionStateFlow step="awaiting_input" feedbackLoops={{ review: 1, test: 0 }} />);

    expect(screen.getByLabelText('Feedback from review')).toHaveAttribute('data-state', 'passed');
    expect(screen.getByLabelText('Feedback from lint and test')).toHaveAttribute('data-state', 'pending');
  });

  it('keeps only the loops with a non-zero count marked', () => {
    render(<SessionStateFlow step="completed" feedbackLoops={{ review: 0, test: 1 }} />);

    expect(screen.getByLabelText('Feedback from review')).toHaveAttribute('data-state', 'pending');
    expect(screen.getByLabelText('Feedback from lint and test')).toHaveAttribute('data-state', 'passed');
  });

  it('labels a bracket only once its loop has been taken', () => {
    const { container, rerender } = render(<SessionStateFlow step="review" />);
    expect(container.querySelector('.session-flow-loop.pending text')).toBeNull();

    rerender(<SessionStateFlow step="build" />);
    expect(screen.getByLabelText('Feedback from review').querySelector('text')).not.toBeNull();
    expect(screen.getByLabelText('Feedback from lint and test').querySelector('text')).toBeNull();
  });
});

