# Prompts Audit 2026-12-17 — Reviewer Brief

Every reviewer model receives this brief unchanged. Each one writes an independent report;
`REPORT.md` cross-references them afterwards.

To run it, give the model this instruction:

> Read `wiki/audits/2026-12-17-prompts/BRIEF.md` and follow it. Your reviewer name is
> `<model name and effort>`. Write your report to `wiki/audits/2026-12-17-prompts/<FILE>.md`.

| Reviewer | Report file | Run by |
|---|---|---|
| Claude Opus 5.5, extra high | `OPUS-5.5.md` | subagent |
| GPT-6.3 Astra, extra high | `GPT-6.3-ASTRA.md` | subagent |
| Gemini 4 Carbon, high | `GEMINI-4-CARBON.md` | manual |
| Muse Spark 1.3, extra high | `MUSE-SPARK-1.3.md` | manual |

---

## Task

Audit every prompt template in `demetra/prompts/` (repository root:
`/Users/alexander/www/vestwell/devex-mcp-dev`, baseline commit `26e7916`). Find problems that
can make the LLM or agent behave wrongly, and sort them into two lists: findings a human must
decide on, and findings an agent can fix without a product decision.

The 16 prompts:

`analyze_ticket.md`, `compose_wiki_page.md`, `decide_fasttrack.md`, `extract_errors.md`,
`extract_questions.md`, `generate_pr_description.md`, `merge_agent.md`, `rebase_agent.md`,
`research_agent.md`, `resolve_questions.md`, `review_agent.md`, `summarize_review.md`,
`test_plan_agent.md`, `tests_agent.md`, `validate_agent.md`, `wiki_description.md`.

Review the prompt text **and** the code around it. A prompt is only correct if it matches how
it is filled, sent and parsed.

## What to look for

- **Contract bugs with code.** Placeholders vs the kwargs or chain inputs that fill them; brace
  escaping (`{{` / `}}`); output format vs the parser or consumer (JSON keys, numbered lists,
  sentinel strings, required headings); content that is sent twice or never sent.
- **Gaps.** No instruction for empty input, nothing to report, unanswerable questions, tool or
  command failure; missing output format; missing guardrails (read-only, do not commit, do not
  push, do not continue a rebase or merge, stay inside scope).
- **Undefined behaviour.** Contradictory or ambiguous instructions, terms with two possible
  meanings, no fallback when the expected case does not happen.
- **Staleness.** References to files, functions, tools, steps, agents, labels, statuses or
  workflows that no longer exist or have changed (for example the recent build/tests agent split
  and the FastTrack flow). Also stale comments or docstrings in code that describe the prompts.
- **Inconsistency.** Between prompts that hand data to each other, and between an agent task
  prompt and the agent definition that runs it (`.opencode/agents/*.md`, including its permission
  rules: a prompt must not ask for an action the agent is denied).
- **Untrusted input.** Ticket text, review output, plan output or diffs inserted into a prompt
  without being marked as data, so instructions inside them could be followed.

Report wording or style only when it can change behaviour. Skip pure nits.

## Where to look

- `demetra/services/llm/prompt.py` — `get_prompt`, the loader and its two delivery paths.
- `demetra/services/llm/openrouter.py` — OpenRouter call sites: system prompt, human message
  template, parser, temperature, `max_tokens`, error handling.
- `demetra/services/llm/parser.py` — output parsers.
- `demetra/services/agents/opencode.py`, `demetra/services/agents/cursor.py`,
  `demetra/services/vcs/merge.py`, `demetra/services/vcs/rebase.py`,
  `demetra/workflows/resolve.py` — agent call sites.
- `.opencode/agents/*.md` — agent definitions (system prompt and permission rules) that receive
  the agent task prompts.
- `demetra/library/constants.py` — sentinels, required sections and other values prompts rely on.
- `demetra/workflows/*.py` — code that consumes prompt output.
- `AGENTS.md` (repository root) — describes intended behaviour; it can be out of date itself.
- `git log` / `git blame` on a prompt — history, to judge staleness.
- `wiki/pages/` — design intent of past sessions (use the WI MCP `wiki_search` tool if you have
  it; do not read `wiki/INDEX.md` whole).

## Rules

- Do not read `wiki/audits/2026-07-30-prompts/` (the previous prompts audit) or any other report
  in `wiki/audits/2026-12-17-prompts/`. Reports must be independent.
- Read-only: do not modify any file except your own report. Do not run the app, workers,
  migrations, agents or paid LLM calls. Read-only `git` commands are fine.
- Verify every claim about code by reading the code, and cite `path:line`. If you could not
  verify a claim, say so and put the finding in the human list with low confidence.
- Each finding goes into exactly one list.
- Cover all 16 prompts. A prompt with no findings still gets a row in the coverage table.

## Severity

- 🔴 Likely wrong behaviour in normal runs, or a broken contract with the code.
- 🟡 Wrong behaviour in an edge case, or an ambiguity a model can reasonably resolve the wrong way.
- 🟢 Low risk: clarity, robustness, consistency.

## Report format

Use exactly this structure. Number human findings `H1, H2, …` and agent findings `A1, A2, …`.

```markdown
# Prompts Audit — <reviewer name>

**Date:** 2026-12-17
**Reviewer:** <model name and effort>
**Scope:** 16 prompts in `demetra/prompts/` at `26e7916`, plus the code that loads, fills, sends and parses them.

## Summary

3–6 sentences: overall state and the most serious problems.

## Coverage

| Prompt | Called from | Delivery | Findings |
|---|---|---|---|
| `analyze_ticket.md` | `demetra/services/llm/openrouter.py:NNN` | OpenRouter system prompt | H2, A1 |
| ... one row per prompt, all 16 ... | | | none |

## Needs human check

Findings that need a person to decide: unclear intent, a design trade-off, a behaviour change,
or a claim you could not verify.

### H1. 🔴 `file.md` — short title

- **Category:** contract bug | gap | undefined behaviour | staleness | inconsistency | untrusted input
- **Evidence:** `demetra/prompts/file.md:12`, `demetra/services/...:NN` — what the text and code say.
- **Problem:** what goes wrong, and when.
- **Decision needed:** the question a human must answer.
- **Confidence:** high | medium | low

## Agent-actionable

Findings with one clearly correct fix that an agent can apply without a product decision.

### A1. 🟡 `file.md` — short title

- **Category:** ...
- **Evidence:** ...
- **Problem:** ...
- **Fix:** the exact change: which file, what to replace or add.
- **Verify:** how to confirm the fix (grep, test, call site to re-read).
- **Confidence:** high | medium | low

## Checked and fine

Short notes on things you checked that turned out to be correct, so the summary can tell
"checked, no issue" apart from "not checked".
```
