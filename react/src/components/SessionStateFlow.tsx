import { Fragment, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { FeedbackLoops } from "../services/api";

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
    steps: ["wiki", "push", "merge", "rebase", "completed", "merged"],
    tone: "success",
    finalSteps: ["completed", "merged"],
  },
];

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
  const activeIndex = step
    ? flow.findIndex((node) => node.steps.includes(step))
    : -1;
  if (activeIndex === -1) return flow.map(() => "upcoming");
  // A step that ends the flow completes it, so it and everything before it read as done.
  if (step && endsFlow(flow[activeIndex], step)) return flow.map(() => "done");
  return flow.map((_, index) => {
    if (index === activeIndex) return "active";
    return index < activeIndex ? "done" : "upcoming";
  });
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
  const candidates = node.steps.filter((step) => step !== "awaiting_input");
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

interface SessionStateFlowProps {
  step?: string | null;
  isResearch?: boolean;
  isChat?: boolean;
  feedbackLoops?: FeedbackLoops | null;
  onStepClick?: (step: string | null) => void;
}

export function SessionStateFlow({
  step,
  isResearch = false,
  isChat = false,
  feedbackLoops,
  onStepClick,
}: SessionStateFlowProps) {
  const flow = useMemo(() => {
    const base = isResearch ? RESEARCH_FLOW : BUILD_FLOW;
    if (!isChat) return base;
    // Chat workflows have no Linear ticket behind the setup step, so the
    // node reads "Setup" instead of "Linear".
    return base.map((node) =>
      node.key === "linear" ? { ...node, label: "Setup" } : node,
    );
  }, [isResearch, isChat]);
  const states = resolveNodeStates(flow, step);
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
  const [anchors, setAnchors] = useState<
    Record<string, { x: number; y: number }>
  >({});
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
      const centers: Record<string, { x: number; y: number }> = {};
      track.querySelectorAll<HTMLElement>("[data-node]").forEach((node) => {
        const rect = node.getBoundingClientRect();
        centers[node.dataset.node ?? ""] = {
          x: rect.left - box.left + rect.width / 2,
          y: rect.top - box.top + rect.height / 2,
        };
      });
      setAnchors(centers);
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
  }, [flow]);

  const currentNode = step
    ? flow.find((node) => node.steps.includes(step))
    : undefined;
  const currentLabel = step
    ? (STEP_LABELS[step] ?? (currentNode && nodeLabel(currentNode, isChat)))
    : undefined;
  const finished =
    step === "completed" ||
    step === "merged" ||
    step === "failed" ||
    step === "awaiting_input";

  return (
    <div className="session-flow">
      <span className="session-flow-status" role="status" aria-live="polite">
        {currentLabel ? `Current step: ${currentLabel}` : ""}
      </span>
      <div
        className={`session-flow-track-wrap${isResearch ? " no-loops" : ""}`}
        ref={trackRef}
      >
        <div className="session-flow-track">
          {flow.map((node, index) => (
            <Fragment key={node.key}>
              {index > 0 && (
                <span className="session-flow-separator" aria-hidden="true" />
              )}
              <button
                type="button"
                className={`session-flow-node tone-${node.tone} ${states[index]}${onStepClick ? " clickable" : ""}`}
                data-state={states[index]}
                data-node={node.key}
                onClick={() =>
                  onStepClickRef.current?.(
                    historyStepForNode(node, states[index], step),
                  )
                }
                aria-label={`History for ${nodeLabel(node, isChat)}`}
              >
                {nodeLabel(node, isChat)}
              </button>
            </Fragment>
          ))}
        </div>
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
      </div>
    </div>
  );
}

export default SessionStateFlow;
