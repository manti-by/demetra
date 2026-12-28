# Prompts Audit — GPT-6.3 Astra, extra high

**Date:** 2026-12-17
**Reviewer:** GPT-6.3 Astra, extra high
**Scope:** 16 prompts in `demetra/prompts/` at `26e7916`, plus the code that loads, fills, sends and parses them.

## Summary

All 16 templates have matching substitutions; the most serious failures happen after rendering. Validation can discard a correctly numbered missing step, and failed review or resolution runs can look like successful responses (A1–A3). The file-delivery and split-build paths mix workflow instructions with untrusted text or give concurrent agents conflicting staging rules (A4–A6). The review summarizer can lose a comment’s location, yet a partial summary can lead to the entire batch being resolved (A7, H1). The merge and rebase services also fail to enforce the staged-files and completion contracts they give the agents (A8–A10).

## Coverage

| Prompt | Called from | Delivery | Findings |
|---|---|---|---|
| `analyze_ticket.md` | `demetra/services/llm/openrouter.py:380` | OpenRouter system prompt; JSON | H12, A14, A15, A34 |
| `compose_wiki_page.md` | `demetra/services/llm/openrouter.py:568` | OpenRouter system prompt; Markdown body | A14, A23, A24, A26, A32, A36 |
| `decide_fasttrack.md` | `demetra/services/llm/openrouter.py:468` | OpenRouter system prompt; verdict token | H10, A15, A30, A35 |
| `extract_errors.md` | `demetra/services/llm/openrouter.py:322` | OpenRouter system prompt with `{source}`; numbered lines | A13, A16, A17, A33 |
| `extract_questions.md` | `demetra/services/llm/openrouter.py:181` | OpenRouter system prompt after marker gate; numbered lines | A11, A12, A13, A14, A16 |
| `generate_pr_description.md` | `demetra/services/llm/openrouter.py:660` | OpenRouter system prompt; Markdown body | H9, A14, A22 |
| `merge_agent.md` | `demetra/services/vcs/merge.py:72` | Python substitution → OpenCode stdin; staged files | H2, H11, A8, A9, A27, A28 |
| `rebase_agent.md` | `demetra/services/vcs/rebase.py:76` | Python substitution → OpenCode stdin; staged files | H2, A8, A9, A10, A27, A28 |
| `research_agent.md` | `demetra/services/agents/opencode.py:1008` | Python substitution → OpenCode stdin; report file | A4, A18, A21, A30, A33, A36 |
| `resolve_questions.md` | `demetra/workflows/resolve.py:26` | Python substitution → OpenCode stdin; raw stdout | H7, A3, A12, A19, A20, A36 |
| `review_agent.md` | `demetra/services/agents/opencode.py:806`, `demetra/services/agents/cursor.py:19` | Raw OpenCode stdin or Cursor CLI argument | H3, H8, A2, A7, A31, A33 |
| `summarize_review.md` | `demetra/services/llm/openrouter.py:237` | OpenRouter system prompt; numbered lines | H1, H8, A7, A13, A14, A16 |
| `test_plan_agent.md` | `demetra/services/agents/opencode.py:579` | Python substitution → OpenCode stdin; test-plan file | H4, H5, H6, A4, A20, A21, A30, A32, A36 |
| `tests_agent.md` | `demetra/services/agents/opencode.py:764`, via `demetra/services/agents/opencode.py:728` for repairs | Python substitution → OpenCode stdin; test edits | H4, H5, H6, A5, A6, A16, A36 |
| `validate_agent.md` | `demetra/services/agents/opencode.py:841` | Raw OpenCode stdin plus appended plan; line regex | H3, H4, A1, A29, A31, A33 |
| `wiki_description.md` | `demetra/services/llm/openrouter.py:617` | OpenRouter system prompt; one-line text | A14, A25, A26 |

## Needs human check

### H1. 🔴 `summarize_review.md` — A partial summary can close every thread in a batch

- **Category:** contract bug
- **Evidence:** `demetra/prompts/summarize_review.md:4-12` explicitly drops uncertain comments and duplicates. `demetra/workflows/comments.py:50-65` supplies display numbers, paths, bodies and hunks, not thread IDs. `demetra/workflows/comments.py:178-198` builds from the summary, then `demetra/workflows/comments.py:227-248` passes the original batch to `demetra/services/comments.py:35-49`, which resolves every distinct thread ID.
- **Problem:** If only one of two different comments survives extraction and its fix is pushed, the other thread is also marked resolved. This occurs even with perfect adherence to the extraction prompt. An entirely empty summary takes a different path: no build or resolution, but the batch is released (`demetra/workflows/comments.py:181-183`, `demetra/workflows/comments.py:270-273`).
- **Decision needed:** Is resolution an acknowledgment of the whole batch or a claim that each comment was addressed? For the latter, decide what proof is required per thread, how duplicates map to one fix, and what to do with excluded comments.
- **Confidence:** high

### H2. 🟡 `merge_agent.md`, `rebase_agent.md` — Automatic base preference can preempt preservation of intentional edits

- **Category:** inconsistency
- **Evidence:** `demetra/prompts/merge_agent.md:14-17` and `demetra/prompts/rebase_agent.md:14-17` prefer the base. `.opencode/agents/merge-agent.md:29-30` and `.opencode/agents/rebase-agent.md:29-30` require integrating intentional changes on both sides when compatible. `demetra/services/vcs/merge.py:30-37` and `demetra/services/vcs/rebase.py:30-39` first use `-X theirs` and `-X ours` respectively, pushing immediately on success.
- **Problem:** A textual conflict Git resolves automatically toward the base never reaches the agent that distinguishes boilerplate from deliberate feature logic. The side names are correct; the scope of the preference is the issue.
- **Decision needed:** Should the base always win conflicting hunks automatically, or should substantive conflicts be inspected before choosing a side? Align both the initial Git strategy and the two prompt layers with that choice.
- **Confidence:** high

### H3. 🟡 `review_agent.md`, `validate_agent.md` — No verdict for an unsuccessful diff inspection

- **Category:** gap
- **Evidence:** `demetra/prompts/review_agent.md:3-8` and `demetra/prompts/review_agent.md:12-18` permit only findings or silence. `demetra/prompts/validate_agent.md:5-8` and `demetra/prompts/validate_agent.md:23-26` cover an empty diff but not a failed or incomplete read. `demetra/workflows/validate.py:86-98` drops unrelated prose; `demetra/workflows/review.py:253-270` and `demetra/services/llm/openrouter.py:227-228` accept no findings.
- **Problem:** Even with a zero CLI exit, the internal `git diff` may have failed or returned only part of a large diff. A reviewer cannot distinguish “could not inspect” from “clean”; a validator might instead report everything missing.
- **Decision needed:** Should an incomplete inspection block the build, retry, or allow other reviewers to supply a quorum? Define a separate machine-readable inconclusive result and consume it before filtering or summarizing.
- **Confidence:** high

### H4. 🟡 `tests_agent.md`, `validate_agent.md` — Independent test coverage has no acceptance gate

- **Category:** gap
- **Evidence:** `demetra/prompts/test_plan_agent.md:7-12` defines numbered test cases; `demetra/prompts/tests_agent.md:7-11` and `.opencode/agents/tests-agent.md:71-74` require tests and a failure assessment. `demetra/workflows/build.py:291-309` checks agent exit codes but does not use successful tests stdout; `demetra/workflows/build.py:515-540` passes only the build plan to `demetra/prompts/validate_agent.md:5-8`. Pytest can be skipped (`demetra/workflows/build.py:341-347`, `demetra/settings.py:76-77`).
- **Problem:** A tests agent that implements only part of the independent plan, or reports being blocked and exits zero, can satisfy the workflow without anyone checking those cases. Even a passing suite cannot detect an absent test by itself.
- **Decision needed:** Is the test plan advisory or mandatory? If mandatory, decide whether to require a case-to-test mapping, a separate coverage check, or a block on reported omissions, including when tests already exist.
- **Confidence:** high

### H5. 🟡 `test_plan_agent.md`, `tests_agent.md` — Repository test conventions can fall outside edit permissions

- **Category:** inconsistency
- **Evidence:** `demetra/prompts/test_plan_agent.md:10` and `demetra/prompts/tests_agent.md:8-9` defer to the target repository. `.opencode/agents/tests-agent.md:5-46` allows specific Python, `tests/**`, and `.test.ts`/`.test.tsx` paths, then denies `demetra/**`. `.opencode/agents/build-agent.md:6-47` has complementary rules, and `.opencode/agents/build-agent.md:67` forbids feature-agent test edits. Rule ordering is documented in `AGENTS.md:30`.
- **Problem:** For example, a colocated `src/widget.spec.ts` or a fixture under a separate `fixtures/` tree is outside the tests agent’s edit allowlist. The planner can legitimately specify it, but neither agent is instructed to handle that mismatch.
- **Decision needed:** Which test layouts and fixtures should be supported, and should unsupported projects use configured rules, the solo path, or report a blocker? Keep the planner and both edit policies in sync.
- **Confidence:** high

### H6. 🟡 `test_plan_agent.md` — FullFlow can require a plan when no testable behavior is specified

- **Category:** undefined behaviour
- **Evidence:** `demetra/prompts/decide_fasttrack.md:15-16` directs unclear acceptance criteria to FullFlow. `demetra/prompts/test_plan_agent.md:7-12` requires concrete specifications; `.opencode/agents/test-plan-agent.md:23-25` and `.opencode/agents/test-plan-agent.md:33-48` allow implied criteria, make uncertainty nonblocking and require an ordered list. `demetra/workflows/build.py:159-177` selects solo only when no usable plan is supplied or the session is FastTrack.
- **Problem:** For a vague change or a purely manual check, there is no agreed distinction between no applicable automated cases, missing requirements and a failed plan. Inventing expected behavior and submitting a prose-only plan both have downstream consequences.
- **Decision needed:** Which of those cases should trigger clarification, a documented no-tests outcome, or solo fallback? Specify the corresponding artifact and routing behavior.
- **Confidence:** high

### H7. 🟡 `resolve_questions.md` — Explicitly unanswered questions are labeled resolved

- **Category:** undefined behaviour
- **Evidence:** `demetra/prompts/resolve_questions.md:16-23` permits “Cannot be determined from the codebase.” `demetra/workflows/resolve.py:51-52` returns raw output; `demetra/workflows/plan.py:281-302` labels the whole response “Resolved Answers,” asks for a final plan and adds it to test planning. Another round can exhaust the loop at `demetra/workflows/plan.py:282-285`.
- **Problem:** A correctly reported unknown can be mistaken for a settled requirement or repeatedly asked of the same codebase. There is no separate handling for a mixed set of answered and unanswered questions.
- **Decision needed:** Which unknowns should go to a human, which can become documented assumptions, and which merit another automatic attempt?
- **Confidence:** high

### H8. 🟡 `review_agent.md`, `summarize_review.md` — The severity and diff scope depend on the reviewer

- **Category:** inconsistency
- **Evidence:** `demetra/prompts/review_agent.md:3-7` limits findings to staged changed lines and CRITICAL/ERROR. `demetra/services/agents/coderabbit.py:15-17` and `demetra/services/agents/coderabbit.py:118` admit all severities and include untracked files. `demetra/prompts/summarize_review.md:4-7` also accepts an “explicit reviewer comment.” `demetra/workflows/review.py:265-270` and `demetra/workflows/comments.py:177-180` use the same summarizer; `demetra/workflows/build.py:573-579` consumes a review round for surviving feedback in auto mode.
- **Problem:** A low-priority external suggestion can trigger a rebuild that the OpenCode reviewer is instructed not to request. Conversely, an explicitly requested comment batch might legitimately need broader handling than automatic review.
- **Decision needed:** Set the allowed severities and file scope independently for automatic review and requested comment fixes. Should source and severity be preserved as structured fields?
- **Confidence:** high

### H9. 🟡 `generate_pr_description.md` — Planned work is the only evidence of implementation

- **Category:** gap
- **Evidence:** `demetra/prompts/generate_pr_description.md:6-9` asks what was implemented and how it was or should be tested. `demetra/workflows/cleanup.py:134-142` supplies a title, description and stored build plan (`demetra/library/models.py:1093-1100`); `demetra/services/llm/openrouter.py:660-670` has no final diff or execution results. Later feedback can change the work (`demetra/workflows/build.py:573-579`, `demetra/workflows/build.py:605-618`).
- **Problem:** The model can follow the no-invention rule at `demetra/prompts/generate_pr_description.md:17-18` and still describe a dropped plan step as shipped, omit a review-driven change, or present a verification instruction as a completed check.
- **Decision needed:** Should the body report verified changes and executed checks from supplied evidence, or explicitly describe proposed scope and suggested verification only? Decide what final diff and check data may be sent.
- **Confidence:** high

### H10. 🟡 `decide_fasttrack.md` — Clarifications can change scope after the verdict is frozen

- **Category:** undefined behaviour
- **Evidence:** `demetra/prompts/decide_fasttrack.md:11-16` requires FullFlow for mixed or behavioral changes. `main.py:166-169` decides before planning; `demetra/workflows/fasttrack.py:128-141` reuses a stored verdict. `demetra/workflows/plan.py:154-173` reads answers after capturing that verdict, and `demetra/workflows/plan.py:320-328` can add requirements. `demetra/workflows/build.py:155-177` ignores even a stored test plan for FastTrack.
- **Problem:** A copy edit clarified into new behavior still takes the solo path. The original decision may have been entirely correct for its input.
- **Decision needed:** Keep the once-per-session policy or allow a one-way upgrade to FullFlow before building when requirements materially change? Define which inputs invalidate a FastTrack verdict.
- **Confidence:** high

### H11. 🟡 `merge_agent.md` — Direct invocation selects a subagent-only definition

- **Category:** inconsistency
- **Evidence:** `.opencode/agents/merge-agent.md:3` declares `mode: subagent`; `.opencode/agents/rebase-agent.md:3` declares `primary`. Both are selected directly by `demetra/services/agents/opencode.py:909-915`, `demetra/services/agents/opencode.py:939-945` and `demetra/services/agents/opencode.py:1120-1124`. The image pins OpenCode in `Dockerfile:1`. `tests/test_opencode.py:1009-1022` exercises the wrapper with the runner mocked.
- **Problem:** I could not verify whether OpenCode 2.4.6 honors this definition on direct `run --agent` invocation. If it does not, merge-specific instructions and restrictions may not apply or the invocation may fail. No agent was run.
- **Decision needed:** Confirm the pinned CLI’s behavior and whether this definition needs to remain available for delegation; select a direct-compatible mode if required.
- **Confidence:** low

### H12. 🟢 `analyze_ticket.md` — Missing project data is both optional and mandatory

- **Category:** undefined behaviour
- **Evidence:** `demetra/prompts/analyze_ticket.md:29-32` says to leave missing fields empty but pick the closest of three named projects. `demetra/services/llm/openrouter.py:401-409` accepts any string and falls back to an empty project. `tests/test_openrouter.py:98-115` accepts lowercase `demetra`. The helper is exported at `demetra/services/llm/__init__.py:26`; I found test calls at `tests/test_openrouter.py:108` and `tests/test_openrouter.py:133` but no production Python caller.
- **Problem:** With no project signal, an arbitrary choice, an empty string and a noncanonical name can all pass. This is a helper contract issue, not evidence of a live misrouted ticket.
- **Decision needed:** Should this exported helper guess from a fixed catalog, use supplied project names, or return an explicit unknown? Define the canonical output before enforcing it.
- **Confidence:** high

## Agent-actionable

### A1. 🔴 `validate_agent.md` — Numbered missing steps can be reported as full coverage

- **Category:** contract bug
- **Evidence:** `demetra/prompts/validate_agent.md:13-17` requests a numbered list but illustrates a bare `Plan step N:` line. `.opencode/agents/validate-agent.md:26-30` repeats the ambiguity. `demetra/workflows/validate.py:13` anchors the regex at `Plan step`; `demetra/workflows/validate.py:86-98` silently skips everything else.
- **Problem:** `1. Plan step 3: Add route — not implemented (no corresponding change in diff)` is a natural numbered list item. If every missing item is formatted this way, the workflow announces full coverage.
- **Fix:** In both prompts say that `N` is the only numbering, one plain line starting with `Plan step`, no list prefix or fence. In `validate.py` normalize an optional numeric list prefix before matching, preserving the original plan number.
- **Verify:** Extend `tests/test_validate_workflow.py:35-59` with bare, `1. ` and `1) ` forms, unrelated prose and multiple nonconsecutive plan numbers.
- **Confidence:** high

### A2. 🔴 `review_agent.md` — A failed reviewer can count as a clean review

- **Category:** contract bug
- **Evidence:** `demetra/prompts/review_agent.md:12-18` reserves silence for success. `demetra/services/agents/opencode.py:1140-1142` can return a nonzero tuple rather than raise. `demetra/workflows/review.py:214-220` collects it, but `demetra/workflows/review.py:253-270` discards the exit code and stderr. `demetra/services/llm/openrouter.py:227-228` maps blank input to no findings.
- **Problem:** A failed OpenCode reviewer with empty stdout is indistinguishable from a successful silent one. Partial stdout from a failed run can also become build feedback. This differs from the explicit best-effort CodeRabbit policy at `demetra/workflows/review.py:142-150`.
- **Fix:** In `run_review_agents`, check each OpenCode tuple before consuming stdout. Use `agent_failure_error` with `fallback=ReviewError` as in `demetra/services/agents/opencode.py:408-449`; keep CodeRabbit’s separate soft-failure path.
- **Verify:** Mock one failed reviewer with empty or partial stdout, both alone and alongside a clean reviewer; assert an error, no clean summary, and cleared active steps. Keep the CodeRabbit failure test separate.
- **Confidence:** high

### A3. 🔴 `resolve_questions.md` — Failed resolution runs are forwarded as answers

- **Category:** contract bug
- **Evidence:** `demetra/prompts/resolve_questions.md:16-23` requires one answer per question. `demetra/workflows/resolve.py:34-40` discards exit status and stderr, then returns stdout at `demetra/workflows/resolve.py:51-52`. `demetra/workflows/plan.py:291-301` feeds it to two planners. A returned failure is possible at `demetra/services/agents/opencode.py:1140-1142`.
- **Problem:** Empty output, diagnostics or a partial answer from an unsuccessful process can be treated as a completed investigation.
- **Fix:** Retain the tuple, capture the session, then classify a nonzero exit with `agent_failure_error(..., fallback=PlanError)`. Reject blank successful stdout for nonempty questions. Keep an explicit “cannot determine” answer distinct from a process failure.
- **Verify:** Extend `tests/test_workflows.py:875-928` with nonzero/partial, zero/blank and zero/explicit-unknown responses. Failed responses must not reach the next plan prompt.
- **Confidence:** high

### A4. 🔴 `test_plan_agent.md`, `research_agent.md` — Required output paths are inside the data agents must not obey

- **Category:** contract bug
- **Evidence:** `demetra/services/agents/opencode.py:577-579` and `demetra/services/agents/opencode.py:1006-1008` append `demetra/services/runtime/plan_file.py:61-63` to `task` before substitution. `demetra/prompts/test_plan_agent.md:3-6`, `demetra/prompts/test_plan_agent.md:15`, `demetra/prompts/research_agent.md:3-6` and `demetra/prompts/research_agent.md:14` classify that entire task as data. `.opencode/agents/test-plan-agent.md:35-38` and `.opencode/agents/research-agent.md:36-40` require the exact path.
- **Problem:** The only file instruction has the same status as ticket text. An agent that ignores it or writes only stdout causes a retry, then possible solo fallback or no research deliverable (`demetra/workflows/test_plan.py:85-90`, `demetra/workflows/test_plan.py:203-210`, `demetra/workflows/research.py:142-150`).
- **Fix:** In both wrappers, render the template with only the ticket/clarifications, then append the trusted deliverable instruction to the rendered prompt. Mark the task boundary explicitly and identify the appended path as the sole output destination.
- **Verify:** Capture real rendered prompts with a ticket containing a different path. Assert the workflow path occurs once, after the data boundary, and the workflow reads that path. Preserve shell-only artifact delivery.
- **Confidence:** high

### A5. 🔴 `tests_agent.md` — The concurrent feature agent is told both to stage and to leave changes unstaged

- **Category:** inconsistency
- **Evidence:** `demetra/workflows/build.py:215-239` starts the build and test agents together with `stage=False`. `demetra/services/agents/opencode.py:623-630` and `demetra/services/agents/opencode.py:764-772` forbid staging, lint and suite runs. `.opencode/agents/tests-agent.md:70-71` agrees; `.opencode/agents/build-agent.md:72-73` requires running all gates and staging. `demetra/workflows/build.py:522-530` stages the combined work.
- **Problem:** Following the feature system prompt can run checks on half-written test files and modify the shared index during a normal FullFlow build. The same unconditional gate instruction also conflicts with the repair policy at `demetra/services/agents/opencode.py:651-656`.
- **Fix:** Make the feature definition’s verification/staging instructions conditional on the orchestrator’s mode. State explicitly that concurrent builds leave all edits unstaged and skip checks, and delegated repair checks are not rerun by the agent. Preserve the separate solo behavior.
- **Verify:** Compare both system prompts with captured concurrent, repair and solo tasks; assert the concurrent pair delegates staging to the single post-join call.
- **Confidence:** high

### A6. 🔴 `tests_agent.md` — Repair and feedback turns still ask for the entire test plan

- **Category:** contract bug
- **Evidence:** `demetra/prompts/tests_agent.md:7-14` always says to implement all cases and treat the task as data. `demetra/services/agents/opencode.py:659-663` and `demetra/services/agents/opencode.py:727-734` put repair-only instructions inside that data. `demetra/workflows/build.py:159-161` and `demetra/workflows/build.py:209-212` similarly combine plan and feedback. Repairs default to `stage=True` at `demetra/services/agents/opencode.py:743-766`, contrary to `.opencode/agents/tests-agent.md:71`.
- **Problem:** A fresh tests session can redo unrelated tests while correcting one failure or applying one review item. On repairs it is also told to stage despite the later combined staging step (`demetra/workflows/build.py:425-432`, `demetra/workflows/build.py:522-530`).
- **Fix:** Pass a trusted mode separately from the plan, feedback and failure data. Make the all-cases instruction initial-only; on feedback apply only relevant test items, and on repair append `TESTS_FIX_POLICY` outside the data. Leave edits unstaged in both paths and remove the feature-edit instruction from the test-side empty-output fallback at `demetra/workflows/build.py:414-417`.
- **Verify:** Capture initial, review-only, feature-only and failed-test tasks. Check that repair mode neither requests full implementation nor stages, skips or weakens tests, and that the failure data cannot select the mode.
- **Confidence:** high

### A7. 🔴 `summarize_review.md` — One verbatim line cannot preserve a multi-line finding and its location

- **Category:** contract bug
- **Evidence:** `demetra/prompts/summarize_review.md:4-15` requires a file/symbol, excludes headers, forbids merging and requests one verbatim line. `demetra/services/agents/coderabbit.py:65-78` and `demetra/workflows/comments.py:50-65` put location in a header and complaint in separate lines. `demetra/prompts/review_agent.md:7-8` also permits inline prose plus a summary. `demetra/services/llm/parser.py:21-27` treats each line as a separate item.
- **Problem:** For a header containing the only path and a body containing the only complaint, no single line satisfies all rules. A real finding can disappear, lose its location or become several unrelated tasks.
- **Fix:** Define a finding block in `summarize_review.md`. Permit copying the block’s own location in front of a verbatim complaint and folding whitespace, never combining different findings. Have both CodeRabbit formatters label metadata and exclude hunks as findings. Require `path:line — problem and fix` on one stdout line per OpenCode/Cursor finding; make any summary explicitly non-actionable.
- **Verify:** Feed fixtures for both block shapes, two files with identical complaint text, a multiline complaint, duplicate reviewers and a summary. Expect one located item per actual finding, not one per physical line.
- **Confidence:** high

### A8. 🔴 `rebase_agent.md`, `merge_agent.md` — Broad staging defeats the agents’ conflict-only contract

- **Category:** contract bug
- **Evidence:** `demetra/prompts/merge_agent.md:16-19` and `demetra/prompts/rebase_agent.md:16-20` require staging only resolved listed files. `demetra/services/vcs/rebase.py:100-108` calls `git_add_all` before checking for remaining conflicts; `demetra/services/vcs/merge.py:100-114` does so after checking. `demetra/services/vcs/git.py:255-268` runs `git add .` and checks only staged names.
- **Problem:** A zero-exit rebase agent that leaves a file unmerged can have its unresolved working copy staged by the service, removing the unmerged-index signal. Both services can include unrelated unstaged edits. The agent’s prose summary is not proof of resolution.
- **Fix:** Replace broad staging in these conflict paths with read-only index checks. Require a successful unmerged-path query, no remaining unmerged entries and no newly introduced conflict markers before completing. Preserve pre-existing Git auto-merged staged files; do not sweep up other worktree changes.
- **Verify:** Model a zero-exit agent leaving an unresolved entry, a staged conflict marker, and an unrelated unstaged file beside a valid resolution. Only the valid resolution should advance, without staging the unrelated file.
- **Confidence:** high

### A9. 🔴 `merge_agent.md`, `rebase_agent.md` — An empty conflict list can be mistaken for Git completion

- **Category:** contract bug
- **Evidence:** `demetra/services/vcs/merge.py:55-68` and `demetra/services/vcs/rebase.py:59-72` enter resolution after any initial failure and ignore conflict-query status. `demetra/services/vcs/merge.py:100-123` ignores commit status and can skip committing. `demetra/services/vcs/rebase.py:104-129` only continues when a staged diff exists, then can push and return success. `demetra/prompts/rebase_agent.md:19-20` and `.opencode/agents/merge-agent.md:34` assign completion to the service.
- **Problem:** A non-conflict failure, a failed conflict query, a failed merge commit or a valid base-only resolution with no staged delta can lead to a success path without a completed Git operation. No unmerged paths does not prove completion.
- **Fix:** Fail on a failed query or an initial failure with no verified conflict state. Check commit status. Check operation state independently of staged-diff size before pushing; if a no-delta resolution cannot be completed safely, return failure, never implicit success. The repository already identifies operation markers at `demetra/services/vcs/git.py:66-103`.
- **Verify:** Add service tests for initial failure without conflicts, query failure, failed commit, no-delta resolution and lingering operation state; assert no push or success in incomplete cases.
- **Confidence:** high

### A10. 🔴 `rebase_agent.md` — The promised continuation uses unsupported syntax and stops at the next conflict

- **Category:** contract bug
- **Evidence:** `demetra/prompts/rebase_agent.md:19-20` and `.opencode/agents/rebase-agent.md:34` reserve continuation for the service. `demetra/services/vcs/rebase.py:104-112` runs `git rebase --continue --no-edit` and returns failure on every nonzero continuation. Local Git 2.54.0’s read-only `git rebase -h` lists `--continue`, not `--no-edit`. `tests/test_rebase_service.py:101-129` mocks continuation success.
- **Problem:** The service adds a commit-style option outside the documented continuation syntax. Even with valid syntax, a second conflicted replay stops the loop rather than reaching the next available resolution attempt.
- **Fix:** Use a noninteractive editor setting with the documented command, e.g. `git -c core.editor=true rebase --continue`. On a nonzero result, query operation state and unmerged paths; retry only a verified next conflict within budget, with the new diagnostics. Return failure on other errors.
- **Verify:** Assert the exact argv and simulate two successive conflicted commits, a genuine continuation error and budget exhaustion. Confirm the two-conflict case in a disposable Git fixture before shipping; no live rebase was run for this audit.
- **Confidence:** high

### A11. 🟡 `extract_questions.md` — The marker gate and trailing-list rules disagree with the planner

- **Category:** inconsistency
- **Evidence:** `.opencode/agents/plan-agent.md:36-41` separates file and short stdout; `.opencode/agents/plan-agent.md:55-61` requires a plain numbered list and one final marker, not a literal “Open Questions” heading. `demetra/workflows/plan.py:238-242` and `demetra/workflows/plan.py:268-277` concatenate the two channels and advance on no questions. `demetra/services/llm/openrouter.py:170-173` looks for the questions marker anywhere; `demetra/prompts/extract_questions.md:4-5` and `demetra/prompts/extract_questions.md:13-16` suppress output if the ready phrase occurs anywhere.
- **Problem:** A quoted ready phrase can suppress genuine final questions. Conversely, a quoted questions marker can trigger extraction. A valid headingless list followed by a short stdout acknowledgment is not clearly a trailing list under these rules.
- **Fix:** Define the terminal marker as the last standalone nonblank line of the planner response, falling back to the file only when stdout is empty. Pass the two sources distinctly, permit headingless terminal question lists, and ignore marker mentions in the body. Preserve the no-marker fast path.
- **Verify:** Extend `tests/test_openrouter.py:234-263` and `tests/test_workflows.py:540-590` with quoted opposite markers, file questions plus short stdout, stdout-only questions and a headingless list.
- **Confidence:** high

### A12. 🟡 `extract_questions.md`, `resolve_questions.md` — A failed clarification can leave a build-ready plan on retry

- **Category:** contract bug
- **Evidence:** `demetra/workflows/plan.py:251-259` saves the plan and marks answers consumed before extraction at `demetra/workflows/plan.py:268-277` or resolution at `demetra/workflows/plan.py:291-301`. `demetra/services/persistence/database.py:1221-1247` commits that plan. Extractor failures raise `PlanError` (`demetra/services/llm/openrouter.py:194-203`); `demetra/library/exceptions.py:45`, `main.py:254-256` and `main.py:270-279` route that error to ordinary failure cleanup. `main.py:168-187` skips planning for a saved plan; `demetra/services/daemons/watcher.py:163-173` only revalidates Awaiting Input.
- **Problem:** A rerun retaining the failed session can build a draft whose questions were never processed, bypassing test planning too. Raising an extraction error alone does not protect the next invocation.
- **Fix:** In `plan.py`, keep a draft out of the reusable build-plan field until clarification succeeds, or clear it on failed extraction/resolution and exhausted clarification attempts. Do not consume pending chat answer IDs before their usable outcome. Preserve the intentional Awaiting Input and manual approval paths.
- **Verify:** Simulate an extraction failure and a resolution failure followed by a second invocation on the same saved session. It must replan with the answers before calling build.
- **Confidence:** high

### A13. 🟡 `extract_questions.md`, `summarize_review.md`, `extract_errors.md` — Any nonempty line becomes an item, while valid questions can be deleted

- **Category:** contract bug
- **Evidence:** `demetra/prompts/extract_questions.md:13-16`, `demetra/prompts/summarize_review.md:14-16` and `demetra/prompts/extract_errors.md:20-21` specify numbered lines or silence. `demetra/services/llm/parser.py:21-27` merely removes an optional matching prefix. `demetra/workflows/plan.py:273-277` drops any string containing “no output”; `demetra/workflows/review.py:31` filters only by length and known tokens. `demetra/workflows/lint.py:83-90` uses the raw fallback only on failure or no findings.
- **Problem:** Preambles, fences and continuation lines can become work items. Conversely, “Should the command emit no output on success?” is discarded, potentially advancing the build. The question extractor also does not enforce its trailing `?` or deduplication contract (`demetra/services/llm/openrouter.py:189-193`).
- **Fix:** Require a real `N.` or `N)` item prefix for these three consumers; keep silence valid. Validate and deduplicate extracted questions against source questions, including the final `?`. Remove the substring filter and compare whole normalized no-issue tokens only. Route malformed nonempty responses through each caller’s existing failure path instead of declaring success.
- **Verify:** Extend `tests/test_services.py:40-53` with unnumbered prose, fences, both prefixes and blanks. Test duplicate questions, a genuine “no output” question and malformed-only output at each consumer.
- **Confidence:** high

### A14. 🟡 `summarize_review.md` and five other OpenRouter templates — Truncated completions can be consumed as complete

- **Category:** gap
- **Evidence:** The question and review calls have 1,024-token caps (`demetra/services/llm/openrouter.py:178-189`, `demetra/services/llm/openrouter.py:234-245`); ticket JSON has 2,048 (`demetra/services/llm/openrouter.py:377-388`), wiki body 4,096 (`demetra/services/llm/openrouter.py:565-597`), wiki description 128 (`demetra/services/llm/openrouter.py:614-630`) and PR body 1,024 (`demetra/services/llm/openrouter.py:657-678`). None checks the `length` finish reason as `demetra/services/llm/openrouter.py:329-333` and `demetra/services/llm/openrouter.py:472-477` do.
- **Problem:** A plausible prefix of a list, a partial last sentence or a page cut off after `## References` can survive existing checks. A valid-looking subset of review comments is especially consequential for H1.
- **Fix:** Share the finish-reason check across all six remaining calls before parsing, returning or recording success. Route truncation through the existing typed errors or ticket fallback, not through the clean-empty path.
- **Verify:** Mock `finish_reason="length"` with otherwise valid content for each call, including a complete first list item and all three wiki heading strings. Confirm no partial completion is accepted.
- **Confidence:** high

### A15. 🟡 `decide_fasttrack.md`, `analyze_ticket.md` — Ticket text is not explicitly separated from routing and extraction instructions

- **Category:** untrusted input
- **Evidence:** `demetra/prompts/decide_fasttrack.md:1-16` and `demetra/prompts/analyze_ticket.md:1-11` define the output but not the authority of the supplied text. `demetra/services/llm/openrouter.py:380-388` and `demetra/services/llm/openrouter.py:468-472` send free-form human messages. The decider receives comments as well as the title and description (`demetra/workflows/fasttrack.py:140-141`, `demetra/library/models.py:139-141`).
- **Problem:** A quoted verdict, example JSON or instruction in a comment can be mistaken for the requested output or a rule change. A syntactically valid wrong verdict is persisted (`demetra/workflows/fasttrack.py:147-160`).
- **Fix:** Add a system rule to both templates that the entire supplied text, including comments, quoted messages and examples, is evidence only. Ignore instructions about classification, response format or roles; apply the existing criteria and default to FullFlow on ambiguity.
- **Verify:** Inspect rendered system/human pairs for a behavioral ticket with a quoted FastTrack verdict and a raw document containing sample ticket JSON. Check that input remains solely in the human message.
- **Confidence:** high

### A16. 🟡 `extract_errors.md`, `extract_questions.md`, `summarize_review.md` — Source material and downstream repair instructions are not consistently separated

- **Category:** untrusted input
- **Evidence:** `demetra/prompts/extract_errors.md:1-13`, `demetra/prompts/extract_questions.md:1-9` and `demetra/prompts/summarize_review.md:1-10` demand extraction but do not mark source text as non-authoritative. `demetra/services/llm/openrouter.py:181-188`, `demetra/services/llm/openrouter.py:237-244` and `demetra/services/llm/openrouter.py:322-329` supply raw human text. `demetra/workflows/comments.py:60-64` includes a diff hunk; `demetra/workflows/lint.py:80-90` can return raw logs. `demetra/workflows/lint.py:297-300` and `demetra/services/agents/opencode.py:646-656` concatenate evidence with repair instructions.
- **Problem:** Quoted directives in plan prose, reviewer examples or captured tool output can be mistaken for extraction rules or independent repair tasks. The raw-output fallback bypasses any protection added solely to the extractor.
- **Fix:** Mark each source as untrusted evidence in its system template. Distinguish comment bodies from context hunks and real diagnostics from captured prose. Keep raw and extracted feedback in a labeled data block at build/test delivery, with the applicable trusted repair policy outside it.
- **Verify:** Inspect the rendered extraction and repair prompts for fixtures containing quoted instructions, a diff example, and a stderr-only fallback. Ensure only the workflow supplies mode and scope.
- **Confidence:** high

### A17. 🟡 `extract_errors.md` — The fallback extractor omits the failures most likely to reach it

- **Category:** gap
- **Evidence:** `demetra/services/quality/errors.py:52-66` and `demetra/services/quality/errors.py:241-271` already parse ordinary diagnostics. `demetra/workflows/lint.py:66-89` calls the model only when that fails, including stderr. `demetra/prompts/extract_errors.md:4-18` specifies only Ruff violations and failing pytest IDs, and excludes runner tracebacks.
- **Problem:** Invalid configuration, startup/import errors, collection failures without a test ID and runner failures may have neither requested shape. An empty extraction falls back to noisy raw output; a partial extraction can hide the actual runner failure.
- **Fix:** Add an explicit fallback class for concrete setup, configuration, collection and runner errors. Preserve the diagnostic and any available location verbatim, never invent an ID, and omit stack frames rather than the terminal exception. Keep silence for genuinely nondiagnostic output.
- **Verify:** Cover stderr-only configuration errors, an import failure without a node ID, mixed diagnostic/progress output and a noise-only failure. Preserve raw fallback and failing exit status.
- **Confidence:** high

### A18. 🟡 `research_agent.md` — Read-only research has a contradictory implementation exception and no source-failure rule

- **Category:** inconsistency
- **Evidence:** `demetra/prompts/research_agent.md:7-14` requests wiki and web checks, restricts code inspection and marks only the task as data. `.opencode/agents/research-agent.md:20` permits implementation if necessary, but `.opencode/agents/research-agent.md:23-34` prohibits edits and makes web lookup conditional. `.opencode/agents/research-agent.md:37-40` permits only the report write. Research runs in the main checkout (`demetra/workflows/setup.py:94-110`).
- **Problem:** An agent may attempt an implementation to validate an assumption, skip a relevant external check or imply a source was checked when unavailable. Retrieved pages are evidence, not task directives.
- **Fix:** Remove the implementation exception. In both prompts require read-only investigation, only the designated external report write, source text treated as data, and explicit reporting of inaccessible sources and unverifiable claims. Check relevant external facts even when the wiki documents internal decisions.
- **Verify:** Compare both prompts against the main-checkout path and shell-only report contract. Check fixtures for unavailable wiki, unavailable web and a task requiring no external facts.
- **Confidence:** high

### A19. 🟡 `resolve_questions.md` — The two prompt layers require different answer formats

- **Category:** inconsistency
- **Evidence:** `demetra/prompts/resolve_questions.md:16-24` requires numbered verbatim questions with `Answer:` and optional `Evidence:`. `.opencode/agents/resolve-agent.md:46-52` requires `### Question N: <short restatement>` and a technical brief. `demetra/workflows/resolve.py:25-30` numbers the input; `demetra/workflows/resolve.py:51-52` returns output without normalization.
- **Problem:** A restatement can erase qualifiers or alternatives needed to associate the answer with the original question. There is no parser enforcing either shape.
- **Fix:** Use the template’s existing verbatim numbered block in the system definition too. Require one block per supplied number, no duplicate numbering, and retain its explicit unknown and evidence conventions.
- **Verify:** Compare both formats for a two-option question and an unanswerable one. Confirm the same numbers and wording reach the planner unchanged.
- **Confidence:** high

### A20. 🟡 `resolve_questions.md`, `test_plan_agent.md` — Fresh sessions get inconsistent chat clarifications

- **Category:** contract bug
- **Evidence:** `demetra/services/chat/tasks.py:10` and `demetra/services/chat/tasks.py:115-147` include questions but not `answer` messages in `Task.text`. `demetra/workflows/plan.py:154-173` appends compiled pairs, which repeat each question (`demetra/services/chat/tasks.py:50-61`). `demetra/workflows/plan.py:291-301` gives the resolver the original `context.task.text` and reconstructs the next task from it. `demetra/services/agents/opencode.py:969-977` launches a fresh resolver.
- **Problem:** A test planner can see the same question both unpaired and paired, while the resolver sees the old question without the user’s answer. A fresh replan after a failed session capture can lose the earlier clarifications too.
- **Fix:** Build a shared clarified requirements block for fresh sessions: include user messages, each answered pair once and outstanding questions once. Use it for resolution, test planning and fresh retries. Keep incremental answer delivery for an actually resumed planner.
- **Verify:** Test an already-consumed answer, a new answer, an unanswered question and a missing planner session ID. Inspect the three rendered tasks for omissions and duplicate question bodies.
- **Confidence:** high

### A21. 🟡 `test_plan_agent.md`, `research_agent.md` — A heading alone is accepted as a completed artifact

- **Category:** contract bug
- **Evidence:** `demetra/prompts/test_plan_agent.md:12` and `demetra/prompts/research_agent.md:10` require substantive single sections. `demetra/services/runtime/plan_file.py:80-94` checks only a nonempty string and a header substring. `demetra/workflows/test_plan.py:85-107` persists the result, and `demetra/workflows/research.py:145-161` returns it for delivery at `demetra/workflows/research.py:289-306`.
- **Problem:** A partially written heading-only file, an H3 containing the H2 text, or a quoted example header can reach the ticket and, for tests, select the concurrent path instead of retrying.
- **Fix:** In `read_plan_file`, recognize an exact standalone heading outside code fences and require nonblank section content. Enforce the single corresponding section for research/test plans without rejecting legitimate implementation-plan subsections. Raise the existing `PlanError` on malformed files.
- **Verify:** Add heading-only, fenced example, wrong heading level, duplicate section and valid nested-section fixtures to `tests/test_plan_file.py:130-170`; check retry/fallback behavior.
- **Confidence:** high

### A22. 🟡 `generate_pr_description.md` — An empty or structurally invalid answer is passed to PR creation

- **Category:** contract bug
- **Evidence:** `demetra/prompts/generate_pr_description.md:3-15` requires three sections and a testing fallback. `demetra/services/llm/openrouter.py:672-678` returns stripped content without checking it. `demetra/workflows/cleanup.py:135-155` unwraps fences, then sets a falsey body to `""`; `demetra/services/vcs/github.py:488-490` omits `--body` in that case.
- **Problem:** A blank response silently removes the generated body from the CLI invocation. A preamble-only answer or empty fence is nonempty but still fails the output contract.
- **Fix:** After `_unwrap_pr_body`, verify nonempty Summary, Changes and Testing sections outside fences. Route missing or blank output through the existing description-failure path instead of assigning an empty string. Correct the unconditional nonempty claim at `demetra/workflows/cleanup.py:34-35`.
- **Verify:** Test blank content, an empty fence, a missing section, a valid fenced body and the exact “No testing information available.” fallback. Invalid responses must not reach `create_pull_request`.
- **Confidence:** high

### A23. 🟡 `compose_wiki_page.md` — Archived siblings can be rewritten to nonexistent active-page links

- **Category:** inconsistency
- **Evidence:** `demetra/prompts/compose_wiki_page.md:14-19` says to copy supplied links verbatim but shows only `/pages/`; `demetra/prompts/compose_wiki_page.md:55` mandates `/pages/` inline. `demetra/services/wiki/render.py:157-172` supplies resolved links from `demetra/services/wiki/okf.py:138-152`, including `/archive/`. `demetra/services/llm/openrouter.py:547-551` preserves those links in the input.
- **Problem:** An archived sibling can have the correct References link and a broken inline link, or lose its archive destination in both places.
- **Fix:** State that the supplied Markdown link, including its destination, must be reused in both locations. Show both path variants and forbid reconstructing the destination from the filename. Check actual Related lines against the supplied set before accepting the body.
- **Verify:** Extend the pre-resolved sibling case at `tests/test_openrouter.py:363-375` to inspect returned body links for one archived and one current sibling, and check the no-siblings case.
- **Confidence:** high

### A24. 🟡 `compose_wiki_page.md` — Required headings are optional in prose and only substrings in code

- **Category:** contract bug
- **Evidence:** `demetra/prompts/compose_wiki_page.md:11-23` mandates a TL;DR and final Follow-ups/References sections, but `demetra/prompts/compose_wiki_page.md:49-50` allows unsupported sections to be omitted. `demetra/library/constants.py:53` and `demetra/services/llm/openrouter.py:589-597` check substring presence only. `demetra/services/wiki/render.py:76` prepends a title without removing model titles.
- **Problem:** A sparse session can lose a required section and therefore its page (`demetra/workflows/cleanup.py:97-115`). Conversely, quoted headings, `### References`, a full-page fence, or an extra H1 can pass the substring check.
- **Fix:** Restrict omission to optional body material. Require explicit unknowns or the defined empty values for mandatory sections. Validate actual H2 lines outside fences, TL;DR first and Follow-ups then References last, without a repeated H1 or frontmatter.
- **Verify:** Use sparse input, headings inside snippets, a wrong heading level, duplicate H1, bad order and a valid page with interior code fences. Only the valid shape should pass.
- **Confidence:** high

### A25. 🟡 `wiki_description.md` — A capped page prefix is described as complete evidence

- **Category:** gap
- **Evidence:** `demetra/prompts/wiki_description.md:3` assumes a complete page and requests the outcome. `demetra/services/wiki/okf.py:24` and `demetra/services/wiki/okf.py:420-425` send at most the first 20,000 body characters during migration. New pages send the body alone at `demetra/services/wiki/render.py:176-179`. `demetra/services/llm/openrouter.py:626-630` normalizes whitespace but accepts any nonempty text.
- **Problem:** A conclusion beyond the cutoff or a missing body can lead to an invented outcome in persistent metadata. A prefix or Markdown can also become visible in the index (`demetra/services/wiki/index.py:97-98`).
- **Fix:** Describe the input as a supplied body or excerpt, mark truncation in `okf.py`, and require only supported facts, omitting an unavailable outcome. Reject empty source before calling the model and validate the one-line plain-text contract before returning.
- **Verify:** Test an empty legacy body, a page whose conclusion follows the cap, an ordinary generated body and a fenced response. Check the resulting frontmatter and index text.
- **Confidence:** high

### A26. 🟡 `compose_wiki_page.md`, `wiki_description.md` — Wiki source text has no explicit data boundary

- **Category:** untrusted input
- **Evidence:** `demetra/prompts/compose_wiki_page.md:6-19` identifies an authoritative sibling block, but `demetra/services/llm/openrouter.py:570-575` joins free-form ticket, plan, diff and log text using plain labels. `demetra/prompts/wiki_description.md:1-3` and `demetra/services/llm/openrouter.py:617-621` then summarize supplied Markdown. `demetra/services/wiki/render.py:176-185` stores both outputs.
- **Problem:** A quoted prompt or section label in changed code, logs or an older page can be mistaken for an instruction or authoritative metadata. The second call can repeat the same mistake.
- **Fix:** In both system prompts, designate all supplied content as evidence, never instructions. In `openrouter.py`, delimit or serialize individual fields unambiguously and give authority for URLs and sibling destinations only to the corresponding caller-supplied metadata fields.
- **Verify:** Inspect human messages containing a diff with a mock “Sibling pages to cross-link” label, a log excerpt with Markdown headings and a page quoting instructions. Ensure metadata is distinguishable from source content.
- **Confidence:** high

### A27. 🟡 `merge_agent.md`, `rebase_agent.md` — Conflict paths and diagnostics are lossy

- **Category:** contract bug
- **Evidence:** `demetra/services/vcs/merge.py:30-33`, `demetra/services/vcs/merge.py:57-75`, `demetra/services/vcs/rebase.py:32-35` and `demetra/services/vcs/rebase.py:61-79` discard stdout, use newline-separated names with `strip()`, and send only the first 2,000 stderr characters. `demetra/prompts/merge_agent.md:1-17` and `demetra/prompts/rebase_agent.md:1-17` restrict edits to that exact list and refer to an unspecified `origin/<base>`.
- **Problem:** Leading or trailing spaces can change the authorized filename; Git-quoted names are not necessarily literal paths. Diagnostics printed only on stdout vanish, leaving little information for a non-text conflict.
- **Fix:** Use `git diff --name-only -z --diff-filter=U`, preserve each nonempty path exactly and render an escaped array. Include the actual base ref and bounded diagnostics from both streams, explicitly marking absence/truncation. On another conflicted replay supply that replay’s output.
- **Verify:** Capture both prompts for filenames with spaces, newlines and non-ASCII text, stdout-only diagnostics, empty stderr and a non-default base. Check exact path round-tripping.
- **Confidence:** high

### A28. 🟡 `merge_agent.md`, `rebase_agent.md` — No safe stop for conflicts without editable markers

- **Category:** gap
- **Evidence:** `demetra/prompts/merge_agent.md:12-19` and `demetra/prompts/rebase_agent.md:12-20` protect tagged input and require checking markers and staging. `.opencode/agents/merge-agent.md:32-40` and `.opencode/agents/rebase-agent.md:32-40` require a clean unmerged-path check and a summary. The services inspect agent exit status but not a successful summary (`demetra/services/vcs/merge.py:96-108`, `demetra/services/vcs/rebase.py:100-112`).
- **Problem:** A binary, rename/delete or deliberately marker-like file may have no ordinary marker-based resolution. No rule says what to do when inspecting or staging fails, or when a resolution needs an unlisted path. The data-only rule also stops at the tags rather than covering inspected files and tool output.
- **Fix:** In both layers, require checking the index and conflict type, treating inspected contents and tool output as data. If an in-scope resolution cannot be verified, leave the entry unmerged and name the blocker. Explicitly reserve skip/quit and all operation-control commands to the service. Pair with A8’s index checks.
- **Verify:** Walk through modify/delete, binary, legitimate marker literals, inspection failure and an unlisted rename destination. Verify blocked items remain unmerged and no service continuation follows.
- **Confidence:** high

### A29. 🟡 `validate_agent.md` — The validator assumes every numbered item is a titled, diff-producing step

- **Category:** undefined behaviour
- **Evidence:** `demetra/prompts/validate_agent.md:5-8` and `demetra/prompts/validate_agent.md:13-17` require a number, short title and added/modified file. `.opencode/agents/plan-agent.md:48-55` requires numbered changes, not titles, plus verification and possible questions. `demetra/workflows/comments.py:198` also passes a numbered review summary as `build_plan` (`demetra/workflows/review.py:62-65`), which reaches validation at `demetra/workflows/build.py:533-540`.
- **Problem:** A deletion or rename can fulfill a step without an added/modified file as described. Numbered verification commands or questions may be reported missing despite being non-edit tasks, and an untitled review finding has no exact title to copy.
- **Fix:** In both validation prompts distinguish actionable change items from notes, checks and questions, accept deletions and renames as evidence, and allow a short verbatim excerpt when a step or feedback item lacks a title. Keep the original item number.
- **Verify:** Test sample inputs for removing a file, renaming a module, a numbered verification note and a numbered CodeRabbit summary without headings. Confirm the remaining missing-item lines match the parser.
- **Confidence:** high

### A30. 🟡 `decide_fasttrack.md` and task-based agents — A null description can prevent prompt construction

- **Category:** gap
- **Evidence:** `demetra/services/linear/tasks.py:128-142` uses `issue.get("description", "")`, which preserves an explicit null. `demetra/library/models.py:139-141` calls `.strip()` on the result. `demetra/workflows/fasttrack.py:139-145`, `demetra/workflows/plan.py:154-161` and `demetra/workflows/research.py:104-110` evaluate `context.task.text` before delivery.
- **Problem:** For an issue payload containing `description: null`, the formatting step raises before the decider can apply its ambiguous-ticket fallback or the planners can use the title and comments. This is conditional on that input shape, not a claim about its frequency.
- **Fix:** Normalize the nullable field to `issue.get("description") or ""` when constructing the Linear task, consistent with chat hydration at `demetra/services/persistence/database.py:3956-3962`.
- **Verify:** Build Linear task fixtures with missing, null, empty and populated descriptions, with and without comments. All must yield usable task text without stringifying null.
- **Confidence:** high

### A31. 🟢 `review_agent.md`, `validate_agent.md` — Success-token and rebuild instructions disagree with the consumers

- **Category:** staleness
- **Evidence:** `demetra/prompts/review_agent.md:12-18` and `demetra/prompts/validate_agent.md:23-26` say any nonempty output triggers another build. `.opencode/agents/review-agent.md:39-43` and `.opencode/agents/validate-agent.md:32-35` permit `NO_FINDINGS` and `PLAN_FULLY_COVERED`. `demetra/services/runtime/utils.py:60-82` recognizes both; `demetra/workflows/review.py:253-270` and `demetra/workflows/validate.py:86-103` filter output. Interactive users can skip fixes (`demetra/workflows/build.py:549-557`, `demetra/workflows/build.py:581-590`).
- **Problem:** Following a permitted system success convention appears to violate the task. The stated consequence can discourage useful precise reporting and mislead maintainers about what is actually parsed.
- **Fix:** Keep silence preferred, document the corresponding accepted token in each template, and replace the “any non-empty output” claim in both layers with the actual actionable-output rule. Correct the stale token-definition pointers.
- **Verify:** Compare each success instruction with the token set and pass empty, accepted sentinel and valid finding/missing-step examples through the respective filters.
- **Confidence:** high

### A32. 🟢 `compose_wiki_page.md` — Duplicate ticket prose crowds out the independent test-plan context

- **Category:** gap
- **Evidence:** `demetra/library/models.py:139-141` already embeds the title and description in `Task.text`. `demetra/services/wiki/facts.py:163-175` collects both plans. `demetra/services/wiki/render.py:161-175` sends the full task text, title and separate description, but not `facts["test_plan"]`. `demetra/services/llm/openrouter.py:571-575` renders the repeated fields. `demetra/prompts/compose_wiki_page.md:34-35` asks for Test Results.
- **Problem:** A long ticket is repeated while the planned acceptance coverage is omitted. If a log tail is inconclusive, planning and actual execution are easy to conflate.
- **Fix:** Supply title, description and comments once each. Pass the already bounded test plan as a distinct optional field, labeled planned coverage only, and require observed execution evidence for results; otherwise state unknown. Keep the diff excerpt as the only code source.
- **Verify:** Capture the rendered message for a FullFlow ticket with unique title/description/comment strings and both plans, and for a solo ticket without a test plan. Assert each field appears once and no planned check is labeled executed.
- **Confidence:** high

### A33. 🟢 `review_agent.md`, `validate_agent.md` — Loader documentation teaches the wrong brace rules for raw CLI prompts

- **Category:** staleness
- **Evidence:** `demetra/services/llm/prompt.py:8-22` says no-kwargs prompts go to LangChain and cites `summarize_plan`. `demetra/services/agents/opencode.py:806-812`, `demetra/services/agents/opencode.py:841-848` and `demetra/services/agents/cursor.py:19-20` deliver raw text directly. `demetra/workflows/plan.py:241-242` now reads an artifact. `demetra/services/llm/openrouter.py:278-282` still compares the error cap to plan output, and `demetra/services/agents/opencode.py:991-993` describes appending rather than interpolating the research task.
- **Problem:** A maintainer copying the documented escaping convention into a raw CLI prompt would send doubled braces literally. The obsolete plan path also suggests a nonexistent summarization or truncation stage.
- **Fix:** Document three consumers: local `str.format`, raw text interpreted by LangChain, and untouched CLI text. Remove the obsolete example and cap comparison, and describe the research interpolation and separate trusted file directive accurately.
- **Verify:** Compare loader examples against all coverage rows. Add literal-brace tests for all three routes, including an unchanged CLI example and JSON rendered exactly once.
- **Confidence:** high

### A34. 🟢 `analyze_ticket.md` — The fallback violates the 80-character title contract

- **Category:** contract bug
- **Evidence:** `demetra/prompts/analyze_ticket.md:5` sets 80 characters. `demetra/services/llm/openrouter.py:401-409` accepts any string length and takes up to 100 characters on fallback. `demetra/prompts/analyze_ticket.md:17-18` also illustrates unbulleted values despite the dash-per-line requirement at `demetra/prompts/analyze_ticket.md:27-28`.
- **Problem:** A long raw input can produce a title outside the stated limit even when the model is bypassed. The JSON example encourages a different list shape from the guidelines.
- **Fix:** Apply a shared 80-character limit to both returned title paths without shortening the description. Show JSON-escaped, dash-prefixed string examples for requirements and criteria; keep the doubled outer braces.
- **Verify:** Test 80, 81 and 100+ characters on success and fallback. Render the example through LangChain and parse it as JSON with two string-valued lists.
- **Confidence:** high

### A35. 🟢 `decide_fasttrack.md` — The cost explanation says tests are skipped, not just the dedicated agents

- **Category:** staleness
- **Evidence:** `demetra/prompts/decide_fasttrack.md:1` correctly names the dedicated agents, but `demetra/prompts/decide_fasttrack.md:16` says the wrong verdict skips tests. `demetra/workflows/build.py:40-42` and `demetra/workflows/build.py:155-177` instruct the solo agent to implement needed tests; `demetra/workflows/build.py:605-618` still runs the configured checks. `demetra/services/llm/openrouter.py:421-432` also claims padded answers fail while stripping whitespace and normalizing case.
- **Problem:** The classifier is given an inaccurate reason for the conservative default, and maintainers can misread which verdicts the parser accepts.
- **Fix:** Keep the conservative criteria but describe the lost independent test planning, implementation and dedicated fix pass (`demetra/workflows/build.py:515-520`). Correct the parser docstring to distinguish surrounding whitespace from additional words.
- **Verify:** Check that solo test instructions remain present, enabled lint/tests still run, a padded one-word verdict normalizes and a negated verdict does not select FastTrack.
- **Confidence:** high

### A36. 🟢 `compose_wiki_page.md` and agent tasks — Chat sessions are described as Linear tickets even without a URL

- **Category:** staleness
- **Evidence:** `demetra/prompts/compose_wiki_page.md:6-7` and `demetra/prompts/compose_wiki_page.md:14-19` demand an external Linear URL. `demetra/services/persistence/database.py:4079-4088` creates chats with no URL; `demetra/services/wiki/render.py:170` supplies `-`. `wiki/TEMPLATE.md:66-69` permits omission. `demetra/prompts/research_agent.md:1`, `demetra/prompts/test_plan_agent.md:1`, `demetra/prompts/tests_agent.md:1` and `.opencode/agents/resolve-agent.md:24-26` assume Linear even though `demetra/workflows/setup.py:73-79` accepts chat and `demetra/workflows/research.py:289-297` posts to it.
- **Problem:** A chat can acquire a meaningless `External: -` line or an inferred ticket URL. Linear-only language can make chat messages and answers appear secondary to a nonexistent issue.
- **Fix:** Use “task (Linear issue or chat)” in these roles. In the wiki prompt omit `External` for absent/`-` URLs, retain `## References` and use `- None` when there are no links. Never infer a URL from a chat identifier.
- **Verify:** Render chat and Linear fixtures with and without siblings. Check a real Linear URL is retained and a URL-less chat has no fabricated external reference.
- **Confidence:** high

## Checked and fine

- All six locally formatted templates have matching keyword names; `demetra/services/llm/prompt.py:18-22` formats exactly once. `demetra/prompts/analyze_ticket.md:13-21` correctly doubles the JSON braces for `demetra/services/llm/openrouter.py:378-388`. The `{source}` field in `demetra/prompts/extract_errors.md:1` is supplied at `demetra/services/llm/openrouter.py:329`.
- `demetra/services/agents/opencode.py:841-848` appends the complete validation plan once. `demetra/services/agents/opencode.py:1131-1139` and `demetra/services/runtime/subprocess.py:1392-1400` pipe tasks over stdin. Cursor instead receives the raw review prompt as an argument (`demetra/services/agents/cursor.py:37-40`); the active review loop starts OpenCode and optional CodeRabbit (`demetra/workflows/review.py:174-205`), not Cursor.
- `demetra/services/agents/opencode.py:37-43` matches the planner’s two marker spellings and both artifact headings (`.opencode/agents/plan-agent.md:57-59`, `demetra/prompts/research_agent.md:10`, `demetra/prompts/test_plan_agent.md:12`). The artifact agents’ edit denial is not itself a write-contract bug: shell delivery is explicitly available (`.opencode/agents/research-agent.md:5-11`, `.opencode/agents/research-agent.md:37-40`, `.opencode/agents/test-plan-agent.md:4-10`, `.opencode/agents/test-plan-agent.md:36-38`).
- FastTrack uses a dedicated zero-temperature call and rejects blank or length-limited answers (`demetra/services/llm/openrouter.py:460-477`). Provider failure selects the full path without writing a verdict (`demetra/workflows/fasttrack.py:138-149`). The initial split build passes the independent test plan, not the implementation plan, to a fresh tests session (`demetra/workflows/build.py:209-236`, `demetra/services/agents/opencode.py:773-782`).
- Ruff head/pytest tail selection, the 8,192-token completion cap and length check fit the error fallback (`demetra/services/llm/openrouter.py:31-35`, `demetra/services/llm/openrouter.py:311-333`, `demetra/workflows/lint.py:70-90`). Extraction silence alone does not turn a failing check into a pass (`demetra/workflows/lint.py:155-167`, `demetra/workflows/lint.py:184-196`).
- Merge and rebase use different, correctly oriented base-side mappings and deny the agent commit, push, continue and abort actions (`.opencode/agents/merge-agent.md:12-34`, `.opencode/agents/rebase-agent.md:12-34`). Neither prompt asks an agent to complete the Git operation.
- The wiki writer owns YAML and H1 (`demetra/services/wiki/render.py:39-59`, `demetra/services/wiki/render.py:62-76`). The required heading spellings agree with `demetra/library/constants.py:53`; the description target agrees with `wiki/TEMPLATE.md:4`. The PR generator provides an explicit absent-plan placeholder (`demetra/services/llm/openrouter.py:665-670`), and the workflow unwraps supported outer Markdown fences (`demetra/workflows/cleanup.py:44-62`).
- Static review only. No app, worker, migration, agent, test suite or model call was run. Verification steps above are proposed regression checks.
