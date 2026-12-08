---
title: 'Agent context handling audit: what each agent is passed and where the tokens go'
generated: {by: demetra, at: '2026-12-08T08:30:58Z'}
description: Audit of how every agent step receives context and how many tokens it spends, measured on production session history and the opencode session store; the build session is never bounded and takes 68% of input tokens, and eight concrete fixes are ranked by impact, none applied yet.
type: investigation
status: stable
session_id: 695b893c-7c61-41b2-8af9-bd3e5a67c894
services: [agents, workflows, llm, linear, quality]
branch: mnt-336-split-plan-and-build-into-independent-build-and-test-agents
tickets: []
tags: [context, tokens, compaction, fork, build-agent, review-agent, plan-loop, pytest, agents-md, audit]
related: [2026-10-16-mnt-234-isolate-session-context.md, 2026-10-16-opencode-v2-session-token-accounting.md, 2026-10-16-mnt-251-session-attribution-accounting.md, 2026-07-23-session-tokens-audit-revalidation.md, 2026-11-10-mnt-308-lint-error-extraction.md, 2026-11-30-ch-17-build-plan-file.md, 2026-12-03-mnt-336-split-plan-and-build-into-independent-build-and-test-agents.md, 2026-08-04-fix-resolve-agent-truncated-context.md]
---

# Agent context handling audit: what each agent is passed and where the tokens go

## TL;DR

The build agent's opencode session is never bounded and accounts for 68% of all input tokens: it forks the plan session, is resumed for every feedback iteration, and is re-forked on every workflow rerun, so it routinely runs at 250K–850K context. Three fixes there (bound the resumed session, stop fork chains, cap raw pytest output) should cut total token volume by roughly a third; that figure is an estimate, not a measurement. Five smaller issues follow: reviewers re-derive the whole diff every round, the plan loop discards its own plan, Linear comments are fed back unfiltered, the per-session baseline keeps growing, and the MNT-336 branch adds fresh sessions per build iteration. Nothing was changed in this session; this page is the findings and the proposed fixes.

---

## Net effect

- A typical ticket spends 60M input tokens (median 38M, max 204M) and 324K output plus reasoning tokens, across 8.2 build runs, 8.9 reviewer runs, 6.6 validates and 1.5 plans.
- 94% of build input is spent in turns above 100K context and 64% above 200K. A 239-character "missing plan items" prompt costs 2.3M tokens to act on.
- Cache hit rates are 95–98% on the main models, so the cost is cache-read volume, latency and answer quality at 300K+ context rather than uncached input. Recorded cost averages $0.95 per ticket, which understates it because several models are flat-rate.
- Forking plan into build is worth keeping for the first iteration: only 7.4% of the build agent's file reads repeat something already in context. The problem is everything after that first iteration.

"Input" on this page means uncached input plus cache reads, i.e. what the model re-reads on each turn.

## Data and method

Everything on ODIN was read-only. Production ran `c91e102` during the measured period, so there is no data for the test-plan and tests agents introduced by MNT-336.

- **Postgres `session_history`** (`kind='invocation'`, exact per-invocation deltas since MNT-251, see [2026-10-16-mnt-251-session-attribution-accounting](/pages/2026-10-16-mnt-251-session-attribution-accounting.md)). Window: 2026-10-17 to 2026-12-07, 45 tickets with at least one build. Reached with `ssh odin`, then `docker exec` into the `demetra_postgres` task with `PGOPTIONS="-c default_transaction_read_only=on"`.
- **opencode session store** at `~/.local/share/opencode/opencode.db` inside the worker container (SQLite, 1.1 GB, opened with `mode=ro`). Tables `session_v2` (3,222 sessions), `session_message` (101K rows: `user`, `assistant`, `system`, `compaction`, ...) hold every turn with its token counts and every tool call with its input and output. This is the only place that shows what actually fills the context.
- **`/var/log/demetra/worker.log*`** for compaction warnings and the raw-output fallback.

Forked sessions copy their parent's messages (ids suffixed `_<seq>`), so per-session totals double count. Wherever a figure below says "own turns", copied messages were excluded by that suffix.

## Token use per step

Source: Postgres, 2026-10-17 onward, research excluded from the share column.

| Step | Runs | Input per run | Context at end (avg / max) | Median turns | Share of input |
|---|---|---|---|---|---|
| build | 370 | 5.0M | 258K / 866K | 201 per forked session | 68.3% |
| review (per model) | 402 | 1.15M | 63K / 484K | 17 | 16.8% |
| plan | 69 | 2.6M | 103K / 232K | 32 | 6.7% |
| review_fixes | 20 | 8.7M | 116K / 243K | 79 | 6.4% |
| validate | 297 | 158K | 28K / 119K | 3 | 1.7% |

OpenRouter helper calls are negligible: `summarize_review` averages 0.7K input tokens, `extract_errors` 4.3K, `extract_questions` 4.4K, `generate_pr_description` 2.1K, `compose_wiki_page` 13.2K (max 22K). Their inputs are already capped (`ERRORS_OUTPUT_MAX_CHARS = 16_000`, `WIKI_DIFF_HUNK_CAP`, `WIKI_BUILD_PLAN_CAP`).

Per opencode session (own and inherited turns, from the session store):

| Agent | Sessions | Turns med / p90 / max | First-turn context | Final context med / p90 / max | Input per session med / p90 |
|---|---|---|---|---|---|
| plan-agent | 122 | 32 / 67 / 231 | 12.8K | 90K / 137K / 232K | 1.9M / 4.3M |
| build-agent, forked | 183 | 201 / 423 / 521 | 12.2K | 265K / 702K / 856K | 33.3M / 122.9M |
| build-agent, fresh | 58 | 47 / 135 / 328 | 14.2K | 85K / 186K / 507K | 2.6M / 25.1M |
| review-agent | 624 | 17 / 39 / 603 | 11.5K | 58K / 97K / 484K | 0.68M / 2.35M |
| validate-agent | 457 | 3 / 8 / 76 | 13.3K | 24K / 34K / 119K | 0.06M / 0.17M |
| research-agent | 150 | 15 / 53 / 121 | 11.6K | 85K / 146K / 365K | 0.75M / 4.96M |

## What each agent is passed

| Agent | Session | Prompt Demetra assembles |
|---|---|---|
| plan | fresh per attempt; resumed only when chat answers exist | `Task.text` (title, description, all unresolved Linear comments), format rules, plan-file path |
| resolve | fresh | original task plus numbered questions (`resolve_questions.md`) |
| build | forks the primary session on the first iteration, then resumes that fork for every later iteration | build plan, then validate gaps, review findings or lint/test errors |
| validate | fresh | `validate_agent.md` plus the full build plan; fetches the staged diff itself |
| review, one per model in `OPENCODE_REVIEW_MODELS` | fresh | static `review_agent.md`; fetches the diff itself |
| review_fixes | fresh build-agent | unresolved PR review threads |
| CI loop (merge, rebase) | resumed build session | extracted lint/test errors |
| test-plan (MNT-336) | fresh | ticket plus resolved answers |
| tests, tests-fix (MNT-336) | fresh on every iteration and every fix attempt | test plan, plus feedback or failing-test output |

Every session also starts with a baseline of roughly 9–22K tokens (medians by agent, month and repository are in finding 7): opencode's system prompt, tool schemas, the codemode and MCP guidance blocks, and the project `AGENTS.md`.

What fills the context after that, by share of tool-output characters:

| Agent | Largest sources |
|---|---|
| plan-agent | `read` 48%, `shell` 17%, `execute` (WI wiki calls) 17%, `grep` 6%, `webfetch` 5% |
| build-agent | `read` 30%, shell command text 24%, shell output 20%, `edit` input 11%, `write` input 5% |
| review-agent | `shell` 47% (mostly `git diff`), `read` 35%, `bash` 7% |
| validate-agent | `shell` 74% (staged diff), `bash` 17% |
| research-agent | `execute` 40%, `webfetch` 38% |

For the build agent, user prompts total 185M characters against 58M characters of tool output (fork copies included), almost entirely because of finding 3.

## Finding 1 — The build session grows without limit

**File:** demetra/workflows/build.py:53

```python
if not await opencode_supports_compaction(target_path=context.worktree_path, environment=context.environment):
    print_message(
        f"Context size ({context_tokens:,} tokens) exceeds threshold ({CONTEXT_COMPACTION_THRESHOLD:,}) "
        "but this opencode version has no compaction command; the fork-once build session bounds context.",
```

The guard is a no-op in production. opencode 2.4.0 has no `run --command`, and `opencode session` offers only `list`, `delete`, `export` and `import`. The warning accounts for about 161 lines in the three most recent worker logs, with an average context of 287K. `CONTEXT_COMPACTION_THRESHOLD` (100K) is therefore never enforced, as [2026-10-16-opencode-v2-session-token-accounting](/pages/2026-10-16-opencode-v2-session-token-accounting.md) predicted.

Context at the end of each build invocation, by iteration within a ticket:

| Iteration | Runs | Context avg | Context max | Input avg |
|---|---|---|---|---|
| 1 | 45 | 197K | 398K | 16.2M |
| 2 | 42 | 207K | 413K | 3.3M |
| 4 | 30 | 253K | 805K | 5.2M |
| 7 | 18 | 334K | 664K | 3.3M |
| 12+ | 94 | 279K | 866K | 2.7M |

Build-agent own turns by context size:

| Context at the turn | Share of build input | Turns |
|---|---|---|
| under 100K | 5.8% | 2,901 |
| 100–200K | 29.9% | 6,582 |
| 200–400K | 42.3% | 5,071 |
| over 400K | 21.9% | 1,363 |

What each kind of prompt costs once the session is that large (own turns, segmented by the user message that started them):

| Prompt to the build agent | Segments | Prompt size (median chars) | Context at start (median) | Turns | Input per segment |
|---|---|---|---|---|---|
| build plan | 139 | 2,508 | 159K | 40.5 | 8.25M |
| numbered feedback (review findings, extracted errors) | 176 | 569 | 227K | 15.2 | 4.01M |
| validate: missing plan items | 136 | 239 | 244K | 9.0 | 2.32M |
| raw pytest or lint output | 141 | 15,527 | 264K | 5.0 | 1.73M |
| review_fixes (PR threads, fresh session) | 29 | 18,468 | 19K | 78.9 | 7.88M |
| other (mostly LLM-summarised plans from before CH-17) | 125 | 1,969 | 209K | 27.2 | 5.07M |

opencode's own auto-compaction did run, but only near the declared model limit: of 68 recorded compactions, most fired between 865K and 975K, because `providers.json` declares `"limit": {"context": 1000000}` for the build model. Five failure rows in `session_history` mention compaction.

**Fix:** run each feedback iteration in a fresh session with a short handoff (the build plan, the changed-file list or `git diff --stat`, and the feedback), keeping the fork only for the first iteration. A cheaper experiment is lowering the declared `limit.context` for the build model to about 200K so opencode's auto-compaction triggers earlier; that was not tested.

## Finding 2 — Reruns fork the previous fork

**File:** demetra/workflows/build.py:124

```python
fork = is_first_build and bool(context.session_id)
```

After the first build, `context.session.session_id` points at the build fork, and it is the primary session. On the next workflow run that does not re-plan (a retry, a rerun, a resume from Awaiting Input), `is_first_build` is true again, so the build forks its own previous fork and inherits the whole earlier build conversation.

Of 183 forked build sessions, 77 are first forks and 106 are forks of forks. Chain depth, read from the `(fork #N)` suffix opencode adds to the title: depth 2 has 37 sessions, depth 3 has 21, depth 4 has 11, and one ticket reached depth 28. This is why a "build plan" prompt starts at a median 159K context when plan sessions end at a median 90K.

[2026-10-16-mnt-234-isolate-session-context](/pages/2026-10-16-mnt-234-isolate-session-context.md) concluded that the plan-to-build fork is worth keeping. That still holds for the first fork; it did not consider reruns.

**Fix:** store the plan session id separately from the primary pointer and fork only from it, or skip the fork when the primary session's agent is already `build-agent`.

## Finding 3 — Raw pytest output is sent as the prompt, uncapped

**File:** demetra/workflows/lint.py:38

```python
    try:
        findings = await extract_errors(
            errors_output=raw_output, source=source, task_id=task_id, environment=environment
        )
    except LintError:
        print_message("Failed to extract the errors, sending the raw output to the build agent.", style="warning")
        return raw_output

    if not findings:
        return raw_output
```

`extract_errors` caps its own LLM input at 16,000 characters, but both fallbacks return the whole raw output. 141 build prompts were raw test output, with a median of 15.5K characters and a maximum of 17.3 MB (roughly 4M tokens); 174 user prompts in the store exceed 60K characters. The fallback fired 8 times on 2026-11-23, after [2026-11-10-mnt-308-lint-error-extraction](/pages/2026-11-10-mnt-308-lint-error-extraction.md) shipped; the largest prompts cluster on 2026-10-27, 2026-11-05/06 and 2026-11-23.

Two things inflate the output before it gets there:

- `pyproject.toml:54` sets `log_cli = true`, so every test prints `live log setup` sections with DEBUG lines.
- `demetra/services/quality/test.py:33` passes only `--quiet --color=no`; there is no `--tb=short` and no logging override.

**Fix:** cap both fallbacks to the window `extract_errors` already reads (head for ruff, tail for pytest), and run pytest with `-o log_cli=false --tb=short`. Write the full output to a file and pass its path plus the capped window, so the complete output stays available to the agent without being put in the prompt.

## Finding 4 — Reviewers each re-derive the whole diff every round

**File:** demetra/prompts/review_agent.md:3

```
- Inspect the staged changes in the current directory with `git diff --staged`.
```

Each of the three review models starts fresh on every round and fetches the diff itself. Across 735 reviewer sessions:

- 73% of shell output is `git diff` or `git show` (21.7M of 29.8M characters), from 1,549 diff calls.
- 118 sessions fetched the diff four or more times. Large diffs are truncated by the tool, and the reviewer then pages through the saved output file with `read` at offsets.
- Reasoning tokens are 7.8 times output tokens (10.8M against 1.4M). For comparison the build agent's ratio is 0.8.
- Round N reviews the full staged diff again, not the change since round N−1.

**Fix:** have Demetra write the staged diff to a file once per round and pass the path with a `--stat` summary. From round 2 on, pass only the delta since the previously reviewed tree plus the previous findings. Use a lower reasoning variant for reviewers (`provider/model#variant`), and verify fixes with one model instead of three.

## Finding 5 — The plan loop throws away its own plan

**File:** demetra/workflows/plan.py:147

```python
        remove_plan_file(path=plan_file)
        ...
            session_id=context.session_id if answer_ids else None,
```

**File:** demetra/workflows/plan.py:242

```python
                "Revisit your plan with these resolved answers, finalize it, "
                "and re-emit the Implementation Plan section."
```

`answer_ids` is only populated for chat tasks. In the Linear plan loop, after the resolve agent answers, the plan agent is told to revisit "your plan" in a fresh session whose plan file was just deleted. It re-explores the repository from nothing at about 2.6M input tokens per plan run, and tickets average 1.5 plan runs. The interactive comment path is worse: `plan.py:267` replaces the whole task with only the comment text.

**Fix:** resume the plan session for the loop, as the chat-answers path already does, or include the previous plan in the prompt and stop deleting the file before the rerun.

## Finding 6 — Linear comments are fed back unfiltered

**File:** demetra/library/models.py:140

```python
            return f"{self.title.strip()}\n({self.description.strip()})\n\nComments:\n{'\n'.join(bodies)}"
```

`extract_comments` (`demetra/services/linear/tasks.py:38`) returns every unresolved comment and reply, including the ones Demetra posted itself. Chat tasks filter with `TASK_CONTEXT_MESSAGE_KINDS = ("message", "question")`; Linear tasks do not.

- Ticket descriptions average 212 characters. Demetra's own Linear comments are far larger: posted plans average 6,053 characters (max 24,800) and failure comments 13,091 (max 68,780).
- Of 337 plan prompts in the store, 72 carried a `Comments:` block, 35 contained a previous "Implementation Plan" and 13 an error dump.

The effect is bounded today (plan prompts are 835 characters at the median, 16K at most), but a ticket re-picked after a failure plans against its own stale plan and stack trace.

**Fix:** apply the same kind filter to Linear tasks, dropping comments Demetra authored (plans, test plans, failures) and keeping human comments and question/answer pairs.

## Finding 7 — The per-session baseline keeps growing

First-turn context of fresh sessions, median by month:

| Agent | Sep | Oct | Nov | Dec |
|---|---|---|---|---|
| build-agent | 11.4K | 11.3K | 16.0K | 22.0K |
| plan-agent | 11.6K | 12.6K | 12.8K | 16.3K |
| review-agent | 11.2K | 11.1K | 11.7K | 15.0K |
| validate-agent | 11.8K | 11.8K | 13.5K | 16.5K |

By repository, the median is 12.0K for demetra, 13.9K for odin, 9.3K for skald and 8.9K for dislexia.

- `AGENTS.md` is 33.7 KB (about 8K tokens) and loads into every session of this repo. Most of it is deployment narrative (the `watcher.py`/`worker.py` and Dockerfile paragraphs) that reviewers and validators never need. For the validate agent, the baseline is more than half of its final context.
- `wiki/INDEX.md` is 66.7 KB (about 17K tokens), and `AGENTS.md` tells agents to skim it before planning or building. It was read in full 41 times since November (22 by the build agent, 12 by the plan agent), while agents made about 890 `WI.wiki_search` calls in the same period.

**Fix:** slim `AGENTS.md` to rules and pointers and move the deployment detail to wiki pages. Replace the "skim `wiki/INDEX.md`" instruction with "use `wiki_search`".

## Finding 8 — MNT-336 adds fresh sessions per build iteration

**File:** demetra/workflows/build.py:171

```python
    tests_task = test_plan if is_first_build else f"{test_plan}\n\nFeedback to apply to the tests:\n{build_plan}"
```

There is no production data for this branch, so this is a forecast from the code.

- The test-plan agent runs fresh after the plan and explores the repo again; expect a plan-sized session (about 2M input tokens).
- The tests agent starts a fresh session on every build iteration, so at the current 8.2 build runs per ticket it re-explores the repository eight times.
- The tests-fix agent starts a fresh session only when the suite still fails after the feature repair; the fix pass rechecks first and returns without it when the suite passes (`MAX_ATTEMPTS["build_fix"]`, default 3 attempts).

**Fix:** resume one tests session across iterations with the same bound proposed in finding 1, and skip the tests agent on iterations whose feedback touches no test.

## Smaller observations

- **Cache hit rate by model.** Main models sit at 93–99% (`deepseek/deepseek-flash` 98.7%, `opencode-go/hy4-flash-free` 94.8%, `openrouter/minimax/minimax-m3` 95.3%). `openrouter/deepseek/deepseek-chat` reaches 7.3% and `openrouter/openrouter/free` 19.9%, so they are poor choices for multi-turn agent steps.
- **Validate is cheap per run** (158K input, 3 turns) but ran 6.6 times per ticket, and its 136 "missing plan items" results each triggered a 2.3M-token build segment.
- **Tool results over 40K characters:** 626 in total, led by reviewer `shell` (195), validate `shell` (73), research `execute` (54) and reviewer `bash` (52).
- **Shell-written files.** 465 build-agent shell calls write files through heredocs, carrying 1.4M characters of command text into context.
- **Research outlier.** One task logged 780 `research` invocation rows on 2026-10-22 ($13.28 of the $26.85 research total). It looks like a loop or an accounting artefact and was not traced.

## Open questions

- Does lowering `limit.context` in `providers.json` make opencode 2.4 compact earlier, and does a compacted build session still finish feedback iterations correctly?
- How much of the inherited plan context does a fresh feedback session need? The proposed handoff (plan, changed files, feedback) is untested.
- Which path produced the 780 research rows on 2026-10-22?
- Whether reasoning text is re-sent as input on later turns for the DeepSeek and MiniMax models (`interleaved.field: reasoning_content`) was not checked; if it is, the reviewer reasoning volume also inflates context.

---

## Follow-ups

- Bound the resumed build session (finding 1) and fix the fork chain (finding 2); these two cover most of the build agent's 68% share.
- Cap the raw-output fallback and quiet pytest (finding 3); small change, removes the multi-megabyte prompts.
- Hand reviewers a diff file and a per-round delta (finding 4).
- Resume the plan session in the plan loop (finding 5) and filter Demetra's own Linear comments (finding 6).
- Slim `AGENTS.md` and drop the instruction to skim `wiki/INDEX.md` (finding 7).
- Re-measure after MNT-336 reaches production to check the forecast in finding 8.

## References

- Related: [2026-10-16-mnt-234-isolate-session-context](/pages/2026-10-16-mnt-234-isolate-session-context.md)
- Related: [2026-10-16-opencode-v2-session-token-accounting](/pages/2026-10-16-opencode-v2-session-token-accounting.md)
- Related: [2026-10-16-mnt-251-session-attribution-accounting](/pages/2026-10-16-mnt-251-session-attribution-accounting.md)
- Related: [2026-07-23-session-tokens-audit-revalidation](/pages/2026-07-23-session-tokens-audit-revalidation.md)
- Related: [2026-11-10-mnt-308-lint-error-extraction](/pages/2026-11-10-mnt-308-lint-error-extraction.md)
- Related: [2026-11-30-ch-17-build-plan-file](/pages/2026-11-30-ch-17-build-plan-file.md)
- Related: [2026-12-03-mnt-336-split-plan-and-build-into-independent-build-and-test-agents](/pages/2026-12-03-mnt-336-split-plan-and-build-into-independent-build-and-test-agents.md)
- Related: [2026-08-04-fix-resolve-agent-truncated-context](/pages/2026-08-04-fix-resolve-agent-truncated-context.md)
