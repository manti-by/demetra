import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import {
  SessionStateFlow,
  BUILD_FLOW,
  BUILD_FEEDBACK,
  BUILD_EDGES,
  CONCURRENT_BUILD_FLOW,
  CONCURRENT_BUILD_STAGES,
  RESEARCH_FLOW,
  loopPath,
  verticalLoopPath,
  forwardEdgePath,
  historyStepForNode,
  loopTrigger,
  resolveLoopState,
  resolveNodeStates,
} from './SessionStateFlow';
import type { NodeRect } from './SessionStateFlow';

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

function nodesLabelled(container: HTMLElement, label: string): HTMLElement[] {
  return Array.from(
    container.querySelectorAll<HTMLElement>('.session-flow-node'),
  ).filter(
    (el) => (el.textContent ?? '').trim().toLowerCase() === label.toLowerCase(),
  );
}

function stateOfLabel(container: HTMLElement, label: string): string | null {
  const [node] = nodesLabelled(container, label);
  expect(node).toBeDefined();
  return node.getAttribute('data-state');
}

function agentChips(container: HTMLElement, step: string): HTMLElement[] {
  return Array.from(
    container.querySelectorAll<HTMLElement>(
      `.session-flow-agent[data-step="${step}"]`,
    ),
  );
}

const CONCURRENT_LABELS = [
  'Draft',
  'Linear',
  'Plan',
  'Test Plan',
  'Build',
  'Tests',
  'Validate',
  'Review',
  'Lint',
  'Test',
  'GitHub',
  'Merged',
];

function buildChain(states: Record<string, string>): NodeView[] {
  return CONCURRENT_LABELS.map((label) => ({
    label,
    state: states[label] ?? 'upcoming',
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
  const concurrentGithub = CONCURRENT_BUILD_FLOW.find(
    (node) => node.key === 'github',
  )!;

  it('uses the reached step while a node is active', () => {
    expect(historyStepForNode(github, 'active', 'wiki')).toBe('wiki');
    expect(historyStepForNode(github, 'active', 'push')).toBe('push');
  });

  it('uses the last step once the node is done', () => {
    expect(historyStepForNode(github, 'done', 'completed')).toBe('completed');
  });

  it('keeps a merged session on the concurrent github node without the merged alias', () => {
    expect(historyStepForNode(concurrentGithub, 'done', 'merged')).toBe(
      'completed',
    );
    expect(historyStepForNode(concurrentGithub, 'done', 'merged')).not.toBe(
      'merged',
    );
  });

  it('keeps the merged step on the legacy github node', () => {
    expect(historyStepForNode(github, 'done', 'merged')).toBe('merged');
  });

  it('uses the merged step for the merged node', () => {
    const merged = CONCURRENT_BUILD_FLOW.find((node) => node.key === 'merged')!;
    expect(historyStepForNode(merged, 'done', 'merged')).toBe('merged');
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

    expect(nodeStates(container)).toEqual(
      buildChain({
        Draft: 'done',
        Linear: 'done',
        Plan: 'done',
        'Test Plan': 'done',
        Build: 'done',
        Tests: 'done',
        Validate: 'active',
      }),
    );
  });

  it('keeps the legacy single-agent chain when the concurrent flag is off', () => {
    const { container } = render(<SessionStateFlow step="validate" concurrent={false} />);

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
      { label: 'Test Plan', state: 'upcoming' },
      { label: 'Build', state: 'upcoming' },
      { label: 'Tests', state: 'upcoming' },
      { label: 'Validate', state: 'upcoming' },
      { label: 'Review', state: 'upcoming' },
      { label: 'Lint', state: 'upcoming' },
      { label: 'Test', state: 'upcoming' },
      { label: 'GitHub', state: 'upcoming' },
      { label: 'Merged', state: 'upcoming' },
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

    expect(nodeStates(container)).toEqual(
      buildChain({ Draft: 'done', Linear: 'done', Plan: 'active' }),
    );
  });

  it('activates the github node for the wiki and push steps', () => {
    const { container } = render(<SessionStateFlow step="wiki" />);

    expect(nodeStates(container)).toEqual(
      buildChain({
        Draft: 'done',
        Linear: 'done',
        Plan: 'done',
        'Test Plan': 'done',
        Build: 'done',
        Tests: 'done',
        Validate: 'done',
        Review: 'done',
        Lint: 'done',
        Test: 'done',
        GitHub: 'active',
      }),
    );
  });

  it('activates the github node for the merge and rebase runs', () => {
    const labels: Array<[string, string]> = [
      ['merge', 'Merge'],
      ['rebase', 'Rebase'],
    ];

    for (const [step, label] of labels) {
      const { container } = render(<SessionStateFlow step={step} />);

      expect(nodeStates(container)).toEqual(
        buildChain({
          Draft: 'done',
          Linear: 'done',
          Plan: 'done',
          'Test Plan': 'done',
          Build: 'done',
          Tests: 'done',
          Validate: 'done',
          Review: 'done',
          Lint: 'done',
          Test: 'done',
          GitHub: 'active',
        }),
      );
      expect(
        container.querySelector('.session-flow-status')?.textContent,
      ).toBe(`Current step: ${label}`);
    }
  });

  it('completes the github node without blinking once the session is completed', () => {
    const { container } = render(<SessionStateFlow step="completed" />);

    expect(nodeStates(container)).toEqual(
      buildChain({
        Draft: 'done',
        Linear: 'done',
        Plan: 'done',
        'Test Plan': 'done',
        Build: 'done',
        Tests: 'done',
        Validate: 'done',
        Review: 'done',
        Lint: 'done',
        Test: 'done',
        GitHub: 'done',
      }),
    );
    expect(container.querySelector('.session-flow-node.active')).toBeNull();
  });

  it('renders the draft node active for a draft chat', () => {
    const { container } = render(<SessionStateFlow step="draft" />);

    expect(nodeStates(container)).toEqual(buildChain({ Draft: 'active' }));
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


function activeLabels(container: HTMLElement): string[] {
  return Array.from(
    container.querySelectorAll<HTMLElement>('.session-flow-node.active'),
  ).map((el) => (el.textContent ?? '').trim().toLowerCase());
}

describe('SessionStateFlow concurrent nodes', () => {
  it('renders the test agents and the merged node alongside the existing stages', () => {
    const { container } = render(<SessionStateFlow step="build" />);

    const labels = nodeStates(container).map((node) =>
      (node.label ?? '').trim().toLowerCase(),
    );

    for (const label of [
      'draft',
      'linear',
      'plan',
      'build',
      'validate',
      'review',
      'lint',
      'test',
      'github',
      'test plan',
      'tests',
      'merged',
    ]) {
      expect(labels).toContain(label);
    }
  });

  it('groups the test plan with the plan stage and the tests with the build stage', () => {
    const planStage = CONCURRENT_BUILD_STAGES.find((stage) =>
      stage.nodes.some((node) => node.label.toLowerCase() === 'plan'),
    );
    const buildStage = CONCURRENT_BUILD_STAGES.find((stage) =>
      stage.nodes.some((node) => node.label.toLowerCase() === 'build'),
    );

    expect(planStage?.nodes.map((node) => node.label.toLowerCase())).toEqual([
      'plan',
      'test plan',
    ]);
    expect(buildStage?.nodes.map((node) => node.label.toLowerCase())).toEqual([
      'build',
      'tests',
    ]);

    const { container } = render(<SessionStateFlow step="build" />);

    const stageOfNode = (label: string) => {
      const [node] = nodesLabelled(container, label);
      const stage = node.closest('.session-flow-stage');
      expect(stage).not.toBeNull();
      return Array.from(stage!.querySelectorAll('.session-flow-node')).map((el) =>
        (el.textContent ?? '').trim().toLowerCase(),
      );
    };

    expect(stageOfNode('test plan')).toEqual(['plan', 'test plan']);
    expect(stageOfNode('tests')).toEqual(['build', 'tests']);
  });

  it('lights the test plan node for the test_plan step', () => {
    const { container } = render(<SessionStateFlow step="test_plan" />);

    expect(stateOfLabel(container, 'test plan')).toBe('active');
    expect(activeLabels(container)).toEqual(['test plan']);
    for (const label of ['build', 'validate', 'review', 'lint', 'test', 'github', 'merged']) {
      expect(stateOfLabel(container, label)).toBe('upcoming');
    }
  });

  it('lights the tests node for the tests step without leaving build active', () => {
    const { container } = render(<SessionStateFlow step="tests" />);

    expect(stateOfLabel(container, 'tests')).toBe('active');
    expect(stateOfLabel(container, 'build')).toBe('done');
    expect(activeLabels(container)).toEqual(['tests']);
  });

  it('maps the fix step to the build node only', () => {
    const { container } = render(<SessionStateFlow step="fix" />);

    expect(stateOfLabel(container, 'build')).toBe('active');
    expect(stateOfLabel(container, 'tests')).not.toBe('active');
    expect(activeLabels(container)).toEqual(['build']);
  });
});

describe('SessionStateFlow concurrent agents', () => {
  it('keeps the build and tests agents active at the same time', () => {
    const { container } = render(
      <SessionStateFlow step="build" activeSteps={['build', 'tests']} />,
    );

    expect(stateOfLabel(container, 'build')).toBe('active');
    expect(stateOfLabel(container, 'tests')).toBe('active');
    expect(stateOfLabel(container, 'plan')).toBe('done');
    expect(stateOfLabel(container, 'test plan')).toBe('done');
    expect(stateOfLabel(container, 'validate')).toBe('upcoming');
    expect(stateOfLabel(container, 'merged')).toBe('upcoming');
    expect(activeLabels(container).sort()).toEqual(['build', 'tests']);
  });

  it('keeps the plan and test plan agents active at the same time', () => {
    const { container } = render(
      <SessionStateFlow step="plan" activeSteps={['plan', 'test_plan']} />,
    );

    expect(stateOfLabel(container, 'plan')).toBe('active');
    expect(stateOfLabel(container, 'test plan')).toBe('active');
    expect(stateOfLabel(container, 'linear')).toBe('done');
    expect(stateOfLabel(container, 'draft')).toBe('done');
    expect(stateOfLabel(container, 'build')).toBe('upcoming');
    expect(activeLabels(container).sort()).toEqual(['plan', 'test plan']);
  });

  it('draws one chip per duplicate review entry', () => {
    const { container } = render(
      <SessionStateFlow step="review" activeSteps={['review', 'review']} />,
    );

    expect(agentChips(container, 'review')).toHaveLength(2);
    expect(container.querySelectorAll('.session-flow-agent')).toHaveLength(2);
    expect(stateOfLabel(container, 'review')).toBe('active');
    expect(nodeStates(container)).toHaveLength(CONCURRENT_LABELS.length);
  });

  it('draws one chip per duplicate validate entry', () => {
    const { container } = render(
      <SessionStateFlow step="validate" activeSteps={['validate', 'validate']} />,
    );

    expect(agentChips(container, 'validate')).toHaveLength(2);
    expect(container.querySelectorAll('.session-flow-agent')).toHaveLength(2);
    expect(stateOfLabel(container, 'validate')).toBe('active');
    expect(nodeStates(container)).toHaveLength(CONCURRENT_LABELS.length);
  });

  it('draws one chip for each of three review entries', () => {
    const { container } = render(
      <SessionStateFlow step="review" activeSteps={['review', 'review', 'review']} />,
    );

    expect(agentChips(container, 'review')).toHaveLength(3);
    expect(container.querySelectorAll('.session-flow-agent')).toHaveLength(3);
    expect(nodeStates(container)).toHaveLength(CONCURRENT_LABELS.length);
  });
});

describe('SessionStateFlow active-list fallbacks', () => {
  it('falls back to the current step when no active list is given', () => {
    const withoutList = render(<SessionStateFlow step="build" />);

    expect(activeLabels(withoutList.container)).toEqual(['build']);

    const withEmptyList = render(<SessionStateFlow step="build" activeSteps={[]} />);

    expect(activeLabels(withEmptyList.container)).toEqual(['build']);
  });

  it('ignores an unknown entry in the active list', () => {
    expect(() =>
      render(<SessionStateFlow step="build" activeSteps={['build', 'nonsense']} />),
    ).not.toThrow();

    const { container } = render(
      <SessionStateFlow step="build" activeSteps={['build', 'nonsense']} />,
    );

    expect(activeLabels(container)).toEqual(['build']);
  });

  it('completes the chain when a terminal step is in the active list', () => {
    const { container } = render(
      <SessionStateFlow step="build" activeSteps={['merged']} />,
    );

    expect(nodeStates(container).every((node) => node.state === 'done')).toBe(true);
    expect(container.querySelector('.session-flow-node.active')).toBeNull();
  });

  it('lights the entries of two stages without blinking anything else', () => {
    const { container } = render(
      <SessionStateFlow step="validate" activeSteps={['validate', 'lint']} />,
    );

    const active = activeLabels(container);
    expect(active.length).toBeGreaterThan(0);
    for (const label of active) {
      expect(['validate', 'lint']).toContain(label);
    }
  });
});

describe('SessionStateFlow merged node', () => {
  it.each([['wiki'], ['push'], ['merge'], ['rebase']])(
    'keeps the merged node upcoming on the %s step',
    (step) => {
      const { container } = render(<SessionStateFlow step={step} />);

      expect(stateOfLabel(container, 'github')).toBe('active');
      expect(stateOfLabel(container, 'merged')).toBe('upcoming');
    },
  );

  it('keeps the merged node upcoming once the session is completed', () => {
    const { container } = render(<SessionStateFlow step="completed" />);

    expect(stateOfLabel(container, 'github')).toBe('done');
    expect(stateOfLabel(container, 'merged')).toBe('upcoming');
  });

  it('completes every node without blinking once the session is merged', () => {
    const { container } = render(
      <SessionStateFlow step="merged" feedbackLoops={{ review: 2, test: 1 }} />,
    );

    expect(nodeStates(container).every((node) => node.state === 'done')).toBe(true);
    expect(container.querySelector('.session-flow-node.active')).toBeNull();
    expect(
      container.querySelector('[aria-label="Feedback from review"]'),
    ).toHaveAttribute('data-state', 'passed');
    expect(
      container.querySelector('[aria-label="Feedback from lint and test"]'),
    ).toHaveAttribute('data-state', 'passed');
  });

  it('orders the merged node after the github node', () => {
    const labels = CONCURRENT_BUILD_FLOW.map((node) => node.label.toLowerCase());

    const { container } = render(<SessionStateFlow step="build" />);
    const rendered = nodeStates(container).map((node) =>
      (node.label ?? '').trim().toLowerCase(),
    );

    expect(labels.indexOf('merged')).toBeGreaterThan(labels.indexOf('github'));
    expect(rendered.indexOf('merged')).toBeGreaterThan(rendered.indexOf('github'));
  });
});

describe('SessionStateFlow merged history step', () => {
  it('reports the merged step from the merged node', () => {
    const onStepClick = vi.fn();
    const { container } = render(
      <SessionStateFlow step="merged" onStepClick={onStepClick} />,
    );

    fireEvent.click(nodesLabelled(container, 'merged')[0]);

    expect(onStepClick).toHaveBeenLastCalledWith('merged');
  });

  it('never reports merged from the github node', () => {
    const onStepClick = vi.fn();
    const { container } = render(
      <SessionStateFlow step="merged" onStepClick={onStepClick} />,
    );

    fireEvent.click(nodesLabelled(container, 'github')[0]);

    expect(onStepClick).toHaveBeenCalledTimes(1);
    expect(onStepClick).not.toHaveBeenCalledWith('merged');
    expect(['wiki', 'push', 'merge', 'rebase', 'completed']).toContain(
      onStepClick.mock.calls[0][0],
    );
  });

  it('keeps the plan and build history steps', () => {
    const onStepClick = vi.fn();
    const { container } = render(
      <SessionStateFlow step="build" onStepClick={onStepClick} />,
    );

    fireEvent.click(nodesLabelled(container, 'plan')[0]);
    expect(onStepClick).toHaveBeenLastCalledWith('plan');

    fireEvent.click(nodesLabelled(container, 'build')[0]);
    expect(onStepClick).toHaveBeenLastCalledWith('build');

    fireEvent.click(nodesLabelled(container, 'merged')[0]);
    expect(onStepClick).toHaveBeenLastCalledWith('merged');
  });
});

describe('SessionStateFlow concurrent flag', () => {
  it('renders the concurrent diagram by default', () => {
    const { container } = render(<SessionStateFlow step="build" />);

    expect(nodesLabelled(container, 'test plan')).toHaveLength(1);
    expect(nodesLabelled(container, 'tests')).toHaveLength(1);
    expect(nodesLabelled(container, 'merged')).toHaveLength(1);
    expect(agentChips(container, 'build')).toHaveLength(1);
  });

  it('renders the legacy single-agent chain with the flag off', () => {
    const { container } = render(<SessionStateFlow step="build" concurrent={false} />);

    const nodes = nodeStates(container);
    expect(nodes).toHaveLength(9);
    expect(container.querySelectorAll('.session-flow-node.active')).toHaveLength(1);
    expect(container.querySelectorAll('.session-flow-agent')).toHaveLength(0);
    expect(new Set(nodes.map((node) => node.label)).size).toBe(nodes.length);
    for (const label of ['test plan', 'tests', 'merged']) {
      expect(nodesLabelled(container, label)).toHaveLength(0);
    }
  });

  it('completes the legacy chain on merged without blinking', () => {
    const { container } = render(
      <SessionStateFlow step="merged" concurrent={false} />,
    );

    expect(container.querySelectorAll('.session-flow-node.active')).toHaveLength(0);
    expect(nodeStates(container).every((node) => node.state === 'done')).toBe(true);
  });
});

describe('SessionStateFlow research and chat chains', () => {
  it('renders only the research chain without the test agents or merged node', () => {
    const { container } = render(<SessionStateFlow step="research" isResearch />);

    expect(nodeStates(container)).toEqual([
      { label: 'Linear', state: 'done' },
      { label: 'Research', state: 'active' },
      { label: 'In Review', state: 'upcoming' },
    ]);
    expect(nodesLabelled(container, 'test plan')).toHaveLength(0);
    expect(nodesLabelled(container, 'tests')).toHaveLength(0);
    expect(nodesLabelled(container, 'merged')).toHaveLength(0);
    expect(container.querySelector('.session-flow-loops')).toBeNull();
    expect(screen.queryByLabelText('Feedback from review')).not.toBeInTheDocument();
  });

  it('completes the research chain once the report moved the ticket', () => {
    const { container } = render(<SessionStateFlow step="researched" isResearch />);

    expect(nodeStates(container)).toEqual([
      { label: 'Linear', state: 'done' },
      { label: 'Research', state: 'done' },
      { label: 'In Review', state: 'done' },
    ]);
  });

  it('renders the setup node and the test agents for a chat build chain', () => {
    const { container } = render(<SessionStateFlow step="initial" isChat />);

    const labels = nodeStates(container).map((node) => node.label);

    expect(labels[0]).toBe('Draft');
    expect(labels[1]).toBe('Setup');
    expect(labels).not.toContain('Linear');
    expect(nodesLabelled(container, 'test plan')).toHaveLength(1);
    expect(nodesLabelled(container, 'tests')).toHaveLength(1);
    expect(nodesLabelled(container, 'merged')).toHaveLength(1);
  });
});

describe('SessionStateFlow test plan edge', () => {
  it('feeds the tests agent from the test plan forward, not back into plan', () => {
    const order = CONCURRENT_BUILD_FLOW.map((node) => node.key);

    expect(BUILD_EDGES).toContainEqual({ from: 'test-plan', to: 'tests' });
    for (const edge of BUILD_EDGES) {
      expect(order.indexOf(edge.from)).toBeLessThan(order.indexOf(edge.to));
    }
    expect(order.indexOf('test-plan')).toBeLessThan(order.indexOf('tests'));
  });

  it('draws the test plan arrow into the tests agent in the rendered diagram', () => {
    const boxes: Record<string, { left: number; top: number; width: number; height: number }> = {
      'test-plan': { left: 0, top: 40, width: 60, height: 20 },
      tests: { left: 100, top: 40, width: 60, height: 20 },
    };
    const spy = vi
      .spyOn(HTMLElement.prototype, 'getBoundingClientRect')
      .mockImplementation(function (this: HTMLElement) {
        const box = boxes[this.dataset?.node ?? ''] ?? {
          left: 0,
          top: 0,
          width: 0,
          height: 0,
        };
        return new DOMRect(box.left, box.top, box.width, box.height);
      });

    try {
      render(<SessionStateFlow step="build" />);

      const edge = screen.getByRole('img', { name: /test.plan feeds tests/i });
      const [path, head] = Array.from(edge.querySelectorAll('path'));
      const numbers = (d: string) =>
        (d.match(/-?\d+(?:\.\d+)?/g) ?? []).map(Number);

      const line = numbers(path.getAttribute('d') ?? '');
      const startX = line[0];
      const endX = line[line.length - 1];
      expect(startX).toBeGreaterThan(
        boxes['test-plan'].left + boxes['test-plan'].width,
      );
      expect(endX).toBeLessThan(boxes.tests.left);
      expect(endX).toBeGreaterThan(startX);

      const arrow = numbers(head.getAttribute('d') ?? '');
      expect(arrow[0]).toBeLessThan(endX);
      expect(arrow[2]).toBe(endX);
    } finally {
      spy.mockRestore();
    }
  });

  it('draws no test plan arrow on the legacy chain or the research chain', () => {
    const legacy = render(<SessionStateFlow step="build" concurrent={false} />);
    expect(
      screen.queryByRole('img', { name: /test.plan feeds tests/i }),
    ).not.toBeInTheDocument();
    legacy.unmount();

    render(<SessionStateFlow step="research" isResearch />);
    expect(
      screen.queryByRole('img', { name: /test.plan feeds tests/i }),
    ).not.toBeInTheDocument();
  });
});

describe('SessionStateFlow feedback brackets with agents', () => {
  it('draws one bracket per loop while two review chips are active', () => {
    const { container } = render(
      <SessionStateFlow step="review" activeSteps={['review', 'review']} />,
    );

    expect(screen.getAllByLabelText('Feedback from review')).toHaveLength(1);
    expect(screen.getAllByLabelText('Feedback from lint and test')).toHaveLength(1);
    expect(agentChips(container, 'review')).toHaveLength(2);
  });

  it('draws each bracket once for a single chip', () => {
    render(<SessionStateFlow step="review" />);

    expect(screen.getAllByLabelText('Feedback from review')).toHaveLength(1);
    expect(screen.getAllByLabelText('Feedback from lint and test')).toHaveLength(1);
  });

  it('keeps the bracket states pending, active and passed', () => {
    const { rerender } = render(<SessionStateFlow step="review" />);
    expect(screen.getByLabelText('Feedback from review')).toHaveAttribute(
      'data-state',
      'pending',
    );

    rerender(<SessionStateFlow step="build" activeSteps={['build', 'tests']} />);
    expect(screen.getByLabelText('Feedback from review')).toHaveAttribute(
      'data-state',
      'active',
    );

    rerender(<SessionStateFlow step="merged" activeSteps={['merged']} />);
    expect(screen.getByLabelText('Feedback from review')).toHaveAttribute(
      'data-state',
      'passed',
    );
  });
});

describe('SessionStateFlow rendered paths', () => {
  it.each([['plan'], ['build'], ['validate'], ['review'], ['merged']])(
    'draws finite paths on the %s step',
    (step) => {
      const { container } = render(<SessionStateFlow step={step} />);
      const paths = Array.from(container.querySelectorAll('path'));

      expect(paths.length).toBeGreaterThan(0);

      for (const path of paths) {
        const d = path.getAttribute('d') ?? '';
        expect(d).not.toBe('');
        expect(d).not.toMatch(/NaN|Infinity|undefined/);

        const numbers = (d.match(/-?\d+(?:\.\d+)?/g) ?? []).map(Number);
        expect(numbers.length).toBeGreaterThanOrEqual(4);
        expect(numbers.every((value) => Number.isFinite(value))).toBe(true);
        expect(Math.max(...numbers) - Math.min(...numbers)).toBeGreaterThan(0);
        expect((d.match(/[A-Za-z]/g) ?? []).length).toBeGreaterThanOrEqual(2);
      }
    },
  );

  it('renders without throwing when measurement yields zeros', () => {
    expect(() => render(<SessionStateFlow step="build" />)).not.toThrow();
  });
});

describe('forwardEdgePath', () => {
  const rect = (
    centerX: number,
    centerY: number,
    width = 40,
    height = 20,
  ): NodeRect => ({
    x: centerX,
    y: centerY,
    left: centerX - width / 2,
    right: centerX + width / 2,
    top: centerY - height / 2,
    bottom: centerY + height / 2,
  });
  const numbers = (d: string) => (d.match(/-?\d+(?:\.\d+)?/g) ?? []).map(Number);

  it('runs from the source right edge into the target left edge with the head pointing forward', () => {
    const from = rect(100, 200);
    const to = rect(300, 200);
    const { path, head } = forwardEdgePath(from, to);

    const pathNumbers = numbers(path);
    const startX = pathNumbers[0];
    const startY = pathNumbers[1];
    const endX = pathNumbers[pathNumbers.length - 1];

    expect(startY).toBe(from.y);
    expect(startX).toBeGreaterThan(from.right);
    expect(startX).toBeLessThan(to.left);
    expect(endX).toBeLessThan(to.left);
    expect(endX).toBeGreaterThan(startX);

    const headNumbers = numbers(head);
    expect(headNumbers[2]).toBe(endX);
    expect(headNumbers[3]).toBe(to.y);
    expect(headNumbers[0]).toBeLessThan(endX);
  });

  it('stacks the edge vertically when the target sits below the source', () => {
    const from = rect(100, 50);
    const to = rect(100, 250);
    const { path, head } = forwardEdgePath(from, to);

    const pathNumbers = numbers(path);
    const startY = pathNumbers[1];
    const endY = pathNumbers[pathNumbers.length - 1];

    expect(pathNumbers[0]).toBe(from.x);
    expect(startY).toBeGreaterThan(from.bottom);
    expect(endY).toBeLessThan(to.top);
    expect(endY).toBeGreaterThan(startY);

    const headNumbers = numbers(head);
    expect(headNumbers[3]).toBe(endY);
    expect(headNumbers[1]).toBeLessThan(endY);
  });

  it('still reaches a target that sits before the source', () => {
    const from = rect(300, 200);
    const to = rect(100, 200);
    const { path, head } = forwardEdgePath(from, to);

    const pathNumbers = numbers(path);
    const endX = pathNumbers[pathNumbers.length - 1];

    expect(pathNumbers.every((value) => Number.isFinite(value))).toBe(true);
    expect(pathNumbers[0]).toBeGreaterThan(from.right);
    expect(endX).toBeLessThan(to.left);

    const headNumbers = numbers(head);
    expect(headNumbers[2]).toBe(endX);
    expect(headNumbers[3]).toBe(to.y);
    expect(headNumbers[0]).toBeLessThan(endX);
  });

  it('stays finite for a zero-length span', () => {
    const anchor = rect(120, 120);
    const { path, head } = forwardEdgePath(anchor, anchor);

    for (const d of [path, head]) {
      expect(d).not.toMatch(/NaN|Infinity|undefined/);
      expect(numbers(d).every((value) => Number.isFinite(value))).toBe(true);
    }
  });

  it('stays finite and inside the span for a narrow gap', () => {
    const from = rect(100, 100, 40, 20);
    const to = rect(130, 100, 40, 20);
    const { path } = forwardEdgePath(from, to);
    const pathNumbers = numbers(path);

    expect(pathNumbers.every((value) => Number.isFinite(value))).toBe(true);
    expect(Math.min(...pathNumbers)).toBeGreaterThanOrEqual(from.left - 1);
    expect(Math.max(...pathNumbers)).toBeLessThanOrEqual(to.right + 1);
  });

  it('keeps the loop bracket finite and clamped on a narrow span', () => {
    const { bracket } = loopPath(10, 9, 1);
    const vertical = verticalLoopPath(10, 9, 1);

    expect(bracket).not.toMatch(/NaN|Infinity|undefined/);
    expect(vertical.bracket).not.toMatch(/NaN|Infinity|undefined/);
    expect(numbers(bracket).every((value) => Number.isFinite(value))).toBe(true);
    expect(numbers(vertical.bracket).every((value) => Number.isFinite(value))).toBe(true);
  });

  it('keeps the loop bracket finite for a zero-length span', () => {
    const { bracket, head } = loopPath(120, 120, 2);
    const vertical = verticalLoopPath(80, 80, 2);

    for (const d of [bracket, head, vertical.bracket, vertical.head]) {
      expect(d).not.toMatch(/NaN|Infinity|undefined/);
      expect(numbers(d).every((value) => Number.isFinite(value))).toBe(true);
    }
  });
});

describe('SessionStateFlow status announcement with agents', () => {
  it('names both active agents in the polite status region', () => {
    render(<SessionStateFlow step="build" activeSteps={['build', 'tests']} />);
    const status = screen.getByRole('status');

    expect(status).toHaveAttribute('aria-live', 'polite');
    expect(status).toHaveTextContent('Build');
    expect(status).toHaveTextContent('Tests');
  });

  it('keeps the single-step announcement for one agent', () => {
    render(<SessionStateFlow step="build" />);

    expect(screen.getByRole('status')).toHaveTextContent('Current step: Build');
  });

  it('leaves the region empty for an unknown step', () => {
    render(<SessionStateFlow step="nonsense" />);

    expect(screen.getByRole('status')).toHaveTextContent('');
  });
});

describe('SessionStateFlow flow labels', () => {
  it('draws the simple FastTrack chain without the test agents or the merged node', () => {
    const { container } = render(
      <SessionStateFlow step="build" labels={['FastTrack']} />,
    );

    const labels = nodeStates(container).map((node) => (node.label ?? '').trim());
    expect(labels).toContain('Plan');
    expect(labels).toContain('Build');
    expect(labels).not.toContain('Test Plan');
    expect(labels).not.toContain('Tests');
    expect(labels).not.toContain('Merged');
    expect(container.querySelector('[data-node="test-plan"]')).toBeNull();
    expect(container.querySelector('[data-node="tests"]')).toBeNull();
    expect(container.querySelector('[data-node="merged"]')).toBeNull();
    expect(container.querySelector('[data-edge="test-plan-tests"]')).toBeNull();
  });

  it('draws the complex FullFlow chain with the test agents and the merged node', () => {
    const { container } = render(
      <SessionStateFlow step="build" labels={['FullFlow']} />,
    );

    for (const label of ['Test Plan', 'Tests', 'Merged']) {
      expect(nodesLabelled(container, label)).toHaveLength(1);
    }
    expect(container.querySelector('[data-edge="test-plan-tests"]')).not.toBeNull();
  });

  it('keeps the complex chain for a session without a decided label', () => {
    for (const labels of [undefined, null, [] as string[], ['Unknown']]) {
      const { container, unmount } = render(
        <SessionStateFlow step="build" labels={labels} />,
      );

      for (const label of ['Test Plan', 'Tests', 'Merged']) {
        expect(nodesLabelled(container, label)).toHaveLength(1);
      }
      unmount();
    }
  });

  it('keeps the research chain unchanged for a labelled session', () => {
    const { container } = render(
      <SessionStateFlow step="research" isResearch labels={['FastTrack']} />,
    );

    expect(nodeStates(container)).toEqual([
      { label: 'Linear', state: 'done' },
      { label: 'Research', state: 'active' },
      { label: 'In Review', state: 'upcoming' },
    ]);
  });

  it('labels the chat entry node Setup in both chains', () => {
    const fastTrack = render(
      <SessionStateFlow step="initial" isChat labels={['FastTrack']} />,
    );
    expect(fastTrack.container.querySelector('[data-node="linear"]')?.textContent).toBe(
      'Setup',
    );
    fastTrack.unmount();

    const fullFlow = render(
      <SessionStateFlow step="initial" isChat labels={['FullFlow']} />,
    );
    expect(fullFlow.container.querySelector('[data-node="linear"]')?.textContent).toBe(
      'Setup',
    );
  });
});
