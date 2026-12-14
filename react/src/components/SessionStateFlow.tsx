import { Fragment, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { FeedbackLoops } from "../services/api";
import { isFastTrack } from "../utils/sessions";

export type FlowNodeState = "done" | "active" | "upcoming";

export type FlowTone = "warning" | "accent" | "success";

export type LoopSource = "review" | "test" | null;

export type LoopState = "pending" | "active" | "passed";

const LOOP_LANE_HEIGHT = 24;
const LOOP_AREA_HEIGHT = 54;
const LOOP_DROP = 2;
const LOOP_HEAD = 10;
const LOOP_HEAD_HALF = 5.5;
const LOOP_RADIUS = 7;
const LOOP_ENTRY_OFFSET = 12;

const V_LOOP_LANE_WIDTH = 18;
const V_LOOP_AREA_WIDTH = 56;
const V_LOOP_DROP = 2;
const V_LOOP_HEAD = 10;
const V_LOOP_HEAD_HALF = 5.5;
const V_LOOP_RADIUS = 7;
const V_LOOP_ENTRY_OFFSET = 12;

const EDGE_GAP = 4;
const EDGE_TOLERANCE = 6;
const EDGE_HEAD = 6;
const EDGE_HEAD_HALF = 3.5;

export interface FlowNode {
  key: string;
  label: string;
  steps: string[];
  tone: FlowTone;
  terminal?: boolean;
  finalSteps?: string[];
  // History step for a done node whose current step is past it: Plan keeps
  // "plan" instead of the later test_plan alias, and Build keeps "build" when
  // no test-failure retry produced a "fix" record.
  doneStep?: string;
}

// A stage is one column of the diagram. Its nodes run in parallel, so a stage
// with two agents draws two stacked cells joined by a connector.
export interface FlowStage {
  key: string;
  steps: string[];
  nodes: FlowNode[];
  terminal?: boolean;
  finalSteps?: string[];
}

export interface FlowEdge {
  from: string;
  to: string;
}

export interface NodeRect {
  x: number;
  y: number;
  left: number;
  right: number;
  top: number;
  bottom: number;
}

export interface FlowFeedback {
  key: Exclude<LoopSource, null>;
  label: string;
  from: string;
  to: string;
  lane: number;
}

export const RESEARCH_FLOW: FlowNode[] = [
  { key: "linear", label: "Linear", steps: ["initial"], tone: "warning" },
  { key: "research", label: "Research", steps: ["research"], tone: "warning" },
  {
    key: "in-review",
    label: "In Review",
    steps: ["researched"],
    tone: "success",
    terminal: true,
  },
];

export const BUILD_FLOW: FlowNode[] = [
  { key: "draft", label: "Draft", steps: ["draft"], tone: "warning" },
  { key: "linear", label: "Linear", steps: ["initial"], tone: "warning" },
  {
    key: "plan",
    label: "Plan",
    steps: ["plan", "awaiting_input", "test_plan"],
    tone: "warning",
    doneStep: "plan",
  },
  { key: "build", label: "Build", steps: ["build", "tests", "fix"], tone: "accent", doneStep: "build" },
  { key: "validate", label: "Validate", steps: ["validate"], tone: "accent" },
  { key: "review", label: "Review", steps: ["review"], tone: "accent" },
  { key: "lint", label: "Lint", steps: ["lint"], tone: "accent" },
  { key: "test", label: "Test", steps: ["test"], tone: "accent" },
  {
    key: "github",
    label: "GitHub",
    steps: ["wiki", "push", "merge", "rebase", "completed"],
    tone: "success",
    finalSteps: ["completed", "merged"],
    doneStep: "completed",
  },
];

// The plan and build stages hold the agents added in MNT-336: the test-plan
// agent runs alongside the plan, and the tests agent alongside the build. The
// merged node records the pull request landing after the GitHub node.
export const CONCURRENT_BUILD_STAGES: FlowStage[] = [
  {
    key: "draft",
    steps: ["draft"],
    nodes: [{ key: "draft", label: "Draft", steps: ["draft"], tone: "warning" }],
  },
  {
    key: "linear",
    steps: ["initial"],
    nodes: [{ key: "linear", label: "Linear", steps: ["initial"], tone: "warning" }],
  },
  {
    key: "plan",
    steps: ["plan", "awaiting_input", "test_plan"],
    nodes: [
      { key: "plan", label: "Plan", steps: ["plan", "awaiting_input"], tone: "warning", doneStep: "plan" },
      { key: "test-plan", label: "Test Plan", steps: ["test_plan"], tone: "warning" },
    ],
  },
  {
    key: "build",
    steps: ["build", "tests", "fix"],
    nodes: [
      { key: "build", label: "Build", steps: ["build", "fix"], tone: "accent", doneStep: "build" },
      { key: "tests", label: "Tests", steps: ["tests"], tone: "accent" },
    ],
  },
  {
    key: "validate",
    steps: ["validate"],
    nodes: [{ key: "validate", label: "Validate", steps: ["validate"], tone: "accent" }],
  },
  {
    key: "review",
    steps: ["review"],
    nodes: [{ key: "review", label: "Review", steps: ["review"], tone: "accent" }],
  },
  {
    key: "lint",
    steps: ["lint"],
    nodes: [{ key: "lint", label: "Lint", steps: ["lint"], tone: "accent" }],
  },
  {
    key: "test",
    steps: ["test"],
    nodes: [{ key: "test", label: "Test", steps: ["test"], tone: "accent" }],
  },
  {
    key: "github",
    steps: ["wiki", "push", "merge", "rebase", "completed"],
    finalSteps: ["completed"],
    nodes: [
      {
        key: "github",
        label: "GitHub",
        steps: ["wiki", "push", "merge", "rebase", "completed"],
        tone: "success",
      },
    ],
  },
  {
    key: "merged",
    steps: ["merged"],
    terminal: true,
    nodes: [{ key: "merged", label: "Merged", steps: ["merged"], tone: "success" }],
  },
];

export const CONCURRENT_BUILD_FLOW: FlowNode[] = CONCURRENT_BUILD_STAGES.flatMap((stage) => stage.nodes);

export const RESEARCH_STAGES: FlowStage[] = RESEARCH_FLOW.map((node) => ({
  key: node.key,
  steps: node.steps,
  nodes: [node],
  terminal: node.terminal,
  finalSteps: node.finalSteps,
}));

// The test plan is the input of the tests agent, so the diagram draws an edge
// from the Test Plan cell into the Tests cell.
export const BUILD_EDGES: FlowEdge[] = [{ from: "test-plan", to: "tests" }];

const STEP_LABELS: Record<string, string> = {
  merge: "Merge",
  rebase: "Rebase",
};

const ENTRY_NODE_KEY = "linear";

const CHAT_ENTRY_LABEL = "Setup";

function nodeLabel(node: FlowNode, isChat: boolean): string {
  return isChat && node.key === ENTRY_NODE_KEY ? CHAT_ENTRY_LABEL : node.label;
}

export const BUILD_FEEDBACK: FlowFeedback[] = [
  {
    key: "review",
    label: "Feedback from review",
    from: "review",
    to: "build",
    lane: 1,
  },
  {
    key: "test",
    label: "Feedback from lint and test",
    from: "test",
    to: "build",
    lane: 2,
  },
];

export function endsFlow(node: FlowNode, step: string): boolean {
  return node.terminal === true || (node.finalSteps?.includes(step) ?? false);
}

export function resolveNodeStates(
  flow: FlowNode[],
  step?: string | null,
): FlowNodeState[] {
  // A step that only appears in ``finalSteps`` still completes the node that
  // declares it, which keeps the legacy chain complete on ``merged``.
  const activeIndex = step
    ? flow.findIndex(
        (node) =>
          node.steps.includes(step) ||
          (node.finalSteps?.includes(step) ?? false),
      )
    : -1;
  if (activeIndex === -1) return flow.map(() => "upcoming");
  if (step && endsFlow(flow[activeIndex], step)) {
    // A terminal step completes the whole flow; a final step completes only
    // its own node, so a chain with a node after it keeps that one upcoming.
    const completedIndex =
      flow[activeIndex].terminal === true ? flow.length - 1 : activeIndex;
    return flow.map((_, index) =>
      index <= completedIndex ? "done" : "upcoming",
    );
  }
  return flow.map((_, index) => {
    if (index === activeIndex) return "active";
    return index < activeIndex ? "done" : "upcoming";
  });
}

// Resolve every node of the concurrent diagram from the whole set of agents
// running at once. Nodes whose steps are active stay active; a node whose agent
// already ran is done, which is what makes `test_plan` finish Plan and `fix`
// finish Tests.
export function resolveConcurrentStates(
  stages: FlowStage[],
  activeSteps: string[],
): FlowNodeState[] {
  const activeSet = new Set(activeSteps);
  const states: FlowNodeState[] = [];
  const activeIndex = activeSteps.length
    ? stages.findIndex(
        (stage) =>
          stage.steps.some((step) => activeSet.has(step)) ||
          (stage.finalSteps?.some((step) => activeSet.has(step)) ?? false),
      )
    : -1;
  if (activeIndex === -1) {
    return stages.flatMap((stage) => stage.nodes.map(() => "upcoming"));
  }
  const activeStage = stages[activeIndex];
  const completesFlow = activeStage.terminal === true;
  const finishesStage =
    activeStage.finalSteps?.some((step) => activeSet.has(step)) ?? false;
  const activeStepIndex = Math.min(
    ...activeStage.steps.map((step, index) =>
      activeSet.has(step) ? index : Number.POSITIVE_INFINITY,
    ),
  );
  stages.forEach((stage, stageIndex) => {
    stage.nodes.forEach((node) => {
      if (node.steps.some((step) => activeSet.has(step))) {
        // The active stage shows its running agents; a step that finished the
        // stage or the flow reads as done instead of blinking.
        states.push(completesFlow || finishesStage ? "done" : "active");
        return;
      }
      if (completesFlow || stageIndex < activeIndex) {
        states.push("done");
        return;
      }
      if (stageIndex > activeIndex) {
        states.push("upcoming");
        return;
      }
      const firstStepIndex = Math.min(
        ...node.steps.map((step) => {
          const index = stage.steps.indexOf(step);
          return index === -1 ? Number.POSITIVE_INFINITY : index;
        }),
      );
      states.push(firstStepIndex < activeStepIndex ? "done" : "upcoming");
    });
  });
  return states;
}

// The loop source doubles as the FeedbackLoops count key: a "review" loop is
// one review→build transition, a "test" loop one lint/test→build transition.
export function loopTrigger(
  previous: string | null,
  step: string | null,
): LoopSource {
  if (step !== "build") return null;
  if (previous === "review") return "review";
  if (previous === "lint" || previous === "test") return "test";
  return null;
}

export function historyStepForNode(
  node: FlowNode,
  state: FlowNodeState,
  currentStep: string | null | undefined,
): string | null {
  // A final step such as "merged" belongs to the node declaring it, so it is
  // a candidate too; the legacy GitHub node keeps the merged step instead of
  // falling back to its doneStep.
  const candidates = [...new Set([...node.steps, ...(node.finalSteps ?? [])])].filter(
    (step) => step !== "awaiting_input",
  );
  if (candidates.length === 0) return null;
  if (state === "done") {
    const index = candidates.indexOf(currentStep ?? "");
    if (index !== -1) return candidates[index];
    return node.doneStep ?? candidates[candidates.length - 1];
  }
  if (state === "active") {
    const index = candidates.indexOf(currentStep ?? "");
    return index === -1 ? candidates[0] : candidates[index];
  }
  return candidates[0];
}

export function resolveLoopState(taken: boolean, finished: boolean): LoopState {
  // Without a loop back there is nothing to report, so the arrow stays dashed.
  if (!taken) return "pending";
  // A finished workflow keeps the loop visible but stops the animation, so a
  // reloaded or completed session reads as history instead of live activity.
  return finished ? "passed" : "active";
}

export function loopPath(
  fromX: number,
  toX: number,
  lane: number,
): { bracket: string; head: string } {
  const depth = lane * LOOP_LANE_HEIGHT;
  const direction = toX >= fromX ? 1 : -1;
  const radius = Math.min(LOOP_RADIUS, Math.abs(toX - fromX) / 2);
  const bracket = [
    `M ${fromX} ${LOOP_DROP}`,
    `V ${depth - radius}`,
    `Q ${fromX} ${depth} ${fromX + direction * radius} ${depth}`,
    `H ${toX - direction * radius}`,
    `Q ${toX} ${depth} ${toX} ${depth - radius}`,
    `V ${LOOP_HEAD}`,
  ].join(" ");
  const head = `M ${toX - LOOP_HEAD_HALF} ${LOOP_HEAD} L ${toX} 3 L ${toX + LOOP_HEAD_HALF} ${LOOP_HEAD}`;
  return { bracket, head };
}

export function verticalLoopPath(
  fromY: number,
  toY: number,
  lane: number,
): { bracket: string; head: string } {
  const depth = lane * V_LOOP_LANE_WIDTH;
  const direction = toY >= fromY ? 1 : -1;
  const radius = Math.min(V_LOOP_RADIUS, Math.abs(toY - fromY) / 2);
  const bracket = [
    `M ${V_LOOP_DROP} ${fromY}`,
    `H ${depth - radius}`,
    `Q ${depth} ${fromY} ${depth} ${fromY + direction * radius}`,
    `V ${toY - direction * radius}`,
    `Q ${depth} ${toY} ${depth - radius} ${toY}`,
    `H ${V_LOOP_HEAD}`,
  ].join(" ");
  const head = `M ${V_LOOP_HEAD} ${toY - V_LOOP_HEAD_HALF} L 3 ${toY} L ${V_LOOP_HEAD} ${toY + V_LOOP_HEAD_HALF}`;
  return { bracket, head };
}

// Draw the edge from a source cell into the cell that consumes its output. The
// two cells sit side by side on the wide layout and one above the other on the
// narrow one, so the route follows the axis they are separated on; an elbow
// covers the case where neither row nor column lines up exactly.
export function forwardEdgePath(
  from: NodeRect,
  to: NodeRect,
): { path: string; head: string } {
  const startX = from.right + EDGE_GAP;
  const endX = to.left - EDGE_GAP;
  if (Math.abs(to.y - from.y) <= EDGE_TOLERANCE && endX > startX) {
    const path = `M ${startX} ${from.y} H ${endX}`;
    const head = `M ${endX - EDGE_HEAD} ${to.y - EDGE_HEAD_HALF} L ${endX} ${to.y} L ${endX - EDGE_HEAD} ${to.y + EDGE_HEAD_HALF}`;
    return { path, head };
  }
  const startY = from.bottom + EDGE_GAP;
  const endY = to.top - EDGE_GAP;
  if (Math.abs(to.x - from.x) <= EDGE_TOLERANCE && endY > startY) {
    const path = `M ${from.x} ${startY} V ${endY}`;
    const head = `M ${to.x - EDGE_HEAD_HALF} ${endY - EDGE_HEAD} L ${to.x} ${endY} L ${to.x + EDGE_HEAD_HALF} ${endY - EDGE_HEAD}`;
    return { path, head };
  }
  const midX = (startX + endX) / 2;
  const path = [
    `M ${startX} ${from.y}`,
    `H ${midX}`,
    `V ${to.y}`,
    `H ${endX}`,
  ].join(" ");
  const head = `M ${endX - EDGE_HEAD} ${to.y - EDGE_HEAD_HALF} L ${endX} ${to.y} L ${endX - EDGE_HEAD} ${to.y + EDGE_HEAD_HALF}`;
  return { path, head };
}

interface LoopBracketProps {
  feedback: FlowFeedback;
  fromX: number;
  toX: number;
  width: number;
  state: LoopState;
}

function LoopBracket({ feedback, fromX, toX, width, state }: LoopBracketProps) {
  const depth = feedback.lane * LOOP_LANE_HEIGHT;
  // Nested brackets enter the target node side by side instead of stacking on one arrowhead.
  const entryX = toX - (feedback.lane - 1) * LOOP_ENTRY_OFFSET + 10;
  const { bracket, head } = loopPath(fromX, entryX, feedback.lane);
  return (
    <svg
      className={`session-flow-loop ${state}`}
      data-state={state}
      role="img"
      aria-label={feedback.label}
      width={Math.max(width, 1)}
      height={LOOP_AREA_HEIGHT}
      viewBox={`0 0 ${Math.max(width, 1)} ${LOOP_AREA_HEIGHT}`}
    >
      <path d={bracket} />
      <path d={head} />
      {state !== "pending" && (
        <text x={(fromX + entryX) / 2} y={depth - 5} textAnchor="middle">
          {feedback.label}
        </text>
      )}
    </svg>
  );
}

function VerticalLoopBracket({
  feedback,
  fromY,
  toY,
  height,
  state,
}: {
  feedback: FlowFeedback;
  fromY: number;
  toY: number;
  height: number;
  state: LoopState;
}) {
  const depth = feedback.lane * V_LOOP_LANE_WIDTH;
  const entryY = toY - (feedback.lane - 1) * V_LOOP_ENTRY_OFFSET + 10;
  const { bracket, head } = verticalLoopPath(fromY, entryY, feedback.lane);
  const labelX = depth + 5;
  const labelY = (fromY + entryY) / 2;
  return (
    <svg
      className={`session-flow-loop vertical ${state}`}
      data-state={state}
      aria-hidden="true"
      width={V_LOOP_AREA_WIDTH}
      height={Math.max(height, 1)}
      viewBox={`0 0 ${V_LOOP_AREA_WIDTH} ${Math.max(height, 1)}`}
    >
      <path d={bracket} />
      <path d={head} />
      {state !== "pending" && (
        <text
          x={labelX}
          y={labelY}
          transform={`rotate(90 ${labelX} ${labelY})`}
        >
          {feedback.label.replace("Feedback from ", "")}
        </text>
      )}
    </svg>
  );
}

function ForwardEdge({
  edge,
  from,
  to,
  width,
  height,
}: {
  edge: FlowEdge;
  from: NodeRect;
  to: NodeRect;
  width: number;
  height: number;
}) {
  const { path, head } = forwardEdgePath(from, to);
  const boxWidth = Math.max(width, 1);
  const boxHeight = Math.max(height, 1);
  return (
    <svg
      className="session-flow-edge"
      data-edge={`${edge.from}-${edge.to}`}
      role="img"
      aria-label={`${edge.from} feeds ${edge.to}`}
      width={boxWidth}
      height={boxHeight}
      viewBox={`0 0 ${boxWidth} ${boxHeight}`}
    >
      <path d={path} />
      <path d={head} />
    </svg>
  );
}

interface SessionStateFlowProps {
  step?: string | null;
  activeSteps?: string[] | null;
  isResearch?: boolean;
  isChat?: boolean;
  feedbackLoops?: FeedbackLoops | null;
  labels?: string[] | null;
  onStepClick?: (step: string | null) => void;
  // The concurrent diagram (parallel agents, forward edges, the merged node) is
  // the full-flow default; a FastTrack session renders the legacy single-agent
  // chain instead, and a caller can still override the choice per render.
  concurrent?: boolean;
}

export function SessionStateFlow({
  step,
  activeSteps,
  isResearch = false,
  isChat = false,
  feedbackLoops,
  labels,
  onStepClick,
  concurrent = !isFastTrack(labels),
}: SessionStateFlowProps) {
  const showConcurrent = concurrent && !isResearch;
  const flow = useMemo(() => {
    const base = isResearch ? RESEARCH_FLOW : BUILD_FLOW;
    if (!isChat) return base;
    // Chat workflows have no Linear ticket behind the setup step, so the
    // node reads "Setup" instead of "Linear".
    return base.map((node) =>
      node.key === "linear" ? { ...node, label: "Setup" } : node,
    );
  }, [isResearch, isChat]);
  const stages = useMemo(() => {
    const base = isResearch ? RESEARCH_STAGES : CONCURRENT_BUILD_STAGES;
    if (!isChat) return base;
    return base.map((stage) => ({
      ...stage,
      nodes: stage.nodes.map((node) =>
        node.key === "linear" ? { ...node, label: "Setup" } : node,
      ),
    }));
  }, [isResearch, isChat]);
  const concurrentNodes = useMemo(
    () => stages.flatMap((stage) => stage.nodes),
    [stages],
  );
  // The API carries every concurrently running agent step; a session without
  // one (older backend, single agent) still has its persisted step.
  const activeSet = useMemo(() => {
    if (activeSteps && activeSteps.length > 0) return activeSteps;
    return step ? [step] : [];
  }, [activeSteps, step]);
  const stateByKey = useMemo(() => {
    const nodes = showConcurrent ? concurrentNodes : flow;
    const states = showConcurrent
      ? resolveConcurrentStates(stages, activeSet)
      : resolveNodeStates(flow, step);
    const statesByKey: Record<string, FlowNodeState> = {};
    nodes.forEach((node, index) => {
      statesByKey[node.key] = states[index] ?? "upcoming";
    });
    return statesByKey;
  }, [showConcurrent, concurrentNodes, flow, stages, activeSet, step]);
  const activeLabels = useMemo(() => {
    const labels: string[] = [];
    const steps = showConcurrent ? activeSet : step ? [step] : [];
    const nodes = showConcurrent ? concurrentNodes : flow;
    for (const activeStep of steps) {
      const node = nodes.find(
        (candidate) =>
          candidate.steps.includes(activeStep) ||
          (candidate.finalSteps?.includes(activeStep) ?? false),
      );
      const label = STEP_LABELS[activeStep] ?? node?.label;
      if (label && !labels.includes(label)) labels.push(label);
    }
    return labels;
  }, [activeSet, concurrentNodes, flow, showConcurrent, step]);
  const currentLabel = activeLabels.length > 0 ? activeLabels.join(", ") : undefined;
  const trackRef = useRef<HTMLDivElement>(null);
  const onStepClickRef = useRef(onStepClick);
  onStepClickRef.current = onStepClick;
  const previousStepRef = useRef<string | null>(null);
  const [takenLoops, setTakenLoops] = useState<
    Record<Exclude<LoopSource, null>, boolean>
  >({
    review: false,
    test: false,
  });
  const [anchors, setAnchors] = useState<Record<string, NodeRect>>({});
  const [trackWidth, setTrackWidth] = useState(0);
  const [trackHeight, setTrackHeight] = useState(0);

  useEffect(() => {
    const trigger = loopTrigger(previousStepRef.current, step ?? null);
    previousStepRef.current = step ?? null;
    if (!trigger) return;
    setTakenLoops((previous) =>
      previous[trigger] ? previous : { ...previous, [trigger]: true },
    );
  }, [step]);

  useLayoutEffect(() => {
    const track = trackRef.current;
    if (!track) return;
    const measure = () => {
      const line = track.querySelector<HTMLElement>(".session-flow-track");
      const box = (line ?? track).getBoundingClientRect();
      const measured: Record<string, NodeRect> = {};
      track.querySelectorAll<HTMLElement>("[data-node]").forEach((node) => {
        const rect = node.getBoundingClientRect();
        const left = rect.left - box.left;
        const top = rect.top - box.top;
        measured[node.dataset.node ?? ""] = {
          x: left + rect.width / 2,
          y: top + rect.height / 2,
          left,
          right: left + rect.width,
          top,
          bottom: top + rect.height,
        };
      });
      setAnchors(measured);
      setTrackWidth(box.width);
      setTrackHeight(box.height);
    };
    measure();
    const observer =
      typeof ResizeObserver === "undefined"
        ? null
        : new ResizeObserver(measure);
    if (observer) {
      observer.observe(track);
    } else {
      window.addEventListener("resize", measure);
    }
    return () => {
      observer?.disconnect();
      window.removeEventListener("resize", measure);
    };
  }, [flow, showConcurrent]);

  const finished =
    step === "completed" ||
    step === "merged" ||
    step === "failed" ||
    step === "awaiting_input";

  const agentsFor = (node: FlowNode): string[] =>
    activeSet.filter((activeStep) => node.steps.includes(activeStep));

  return (
    <div className="session-flow">
      <span className="session-flow-status" role="status" aria-live="polite">
        {currentLabel ? `Current step: ${currentLabel}` : ""}
      </span>
      <div
        className={`session-flow-track-wrap${isResearch ? " no-loops" : ""}`}
        ref={trackRef}
      >
        {showConcurrent ? (
          <div className="session-flow-track concurrent">
            {stages.map((stage, stageIndex) => (
              <Fragment key={stage.key}>
                {stageIndex > 0 && (
                  <span className="session-flow-separator" aria-hidden="true" />
                )}
                <div className="session-flow-stage" data-stage={stage.key}>
                  {stage.nodes.map((node) => {
                    const state = stateByKey[node.key] ?? "upcoming";
                    return (
                      <div className="session-flow-cell" key={node.key}>
                        <button
                          type="button"
                          className={`session-flow-node tone-${node.tone} ${state}${onStepClick ? " clickable" : ""}`}
                          data-state={state}
                          data-node={node.key}
                          onClick={() =>
                            onStepClickRef.current?.(
                              historyStepForNode(node, state, step),
                            )
                          }
                          aria-label={`History for ${node.label}`}
                        >
                          {node.label}
                        </button>
                        <div className="session-flow-agents" aria-hidden="true">
                          {agentsFor(node).map((activeStep, index) => (
                            <span
                              className={`session-flow-agent tone-${node.tone}`}
                              data-step={activeStep}
                              key={`${activeStep}-${index}`}
                            />
                          ))}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </Fragment>
            ))}
          </div>
        ) : (
          <div className="session-flow-track">
            {flow.map((node, index) => (
              <Fragment key={node.key}>
                {index > 0 && (
                  <span className="session-flow-separator" aria-hidden="true" />
                )}
                <button
                  type="button"
                  className={`session-flow-node tone-${node.tone} ${stateByKey[node.key] ?? "upcoming"}${onStepClick ? " clickable" : ""}`}
                  data-state={stateByKey[node.key] ?? "upcoming"}
                  data-node={node.key}
                  onClick={() =>
                    onStepClickRef.current?.(
                      historyStepForNode(
                        node,
                        stateByKey[node.key] ?? "upcoming",
                        step,
                      ),
                    )
                  }
                  aria-label={`History for ${nodeLabel(node, isChat)}`}
                >
                  {nodeLabel(node, isChat)}
                </button>
              </Fragment>
            ))}
          </div>
        )}
        {!isResearch && (
          <>
            <div className="session-flow-loops">
              {BUILD_FEEDBACK.map((feedback) => {
                const from = anchors[feedback.from];
                const to = anchors[feedback.to];
                if (from === undefined || to === undefined) return null;
                return (
                  <LoopBracket
                    key={feedback.key}
                    feedback={feedback}
                    fromX={from.x}
                    toX={to.x}
                    width={trackWidth}
                    state={resolveLoopState(
                      takenLoops[feedback.key] ||
                        (feedbackLoops?.[feedback.key] ?? 0) > 0,
                      finished,
                    )}
                  />
                );
              })}
            </div>
            <div className="session-flow-loops-vertical" aria-hidden="true">
              {BUILD_FEEDBACK.map((feedback) => {
                const from = anchors[feedback.from];
                const to = anchors[feedback.to];
                if (from === undefined || to === undefined) return null;
                return (
                  <VerticalLoopBracket
                    key={feedback.key}
                    feedback={feedback}
                    fromY={from.y}
                    toY={to.y}
                    height={trackHeight}
                    state={resolveLoopState(
                      takenLoops[feedback.key] ||
                        (feedbackLoops?.[feedback.key] ?? 0) > 0,
                      finished,
                    )}
                  />
                );
              })}
            </div>
          </>
        )}
        {showConcurrent && (
          <div className="session-flow-edges">
            {BUILD_EDGES.map((edge) => {
              const from = anchors[edge.from];
              const to = anchors[edge.to];
              if (from === undefined || to === undefined) return null;
              return (
                <ForwardEdge
                  key={`${edge.from}-${edge.to}`}
                  edge={edge}
                  from={from}
                  to={to}
                  width={trackWidth}
                  height={trackHeight}
                />
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}

export default SessionStateFlow;
