# demetra Wiki — Open Questions

Questions raised by the Consistency Agent when wiki pages disagree and the discrepancy could not
be resolved from the codebase, connected MCPs, or other data sources. A human answers inline in
the **Answer** field; on its next run the Consistency Agent applies the answer to the affected
pages and moves the entry to **Resolved**.

## Open

### Q-002 — MAX_RUN_ATTEMPTS / MAX_PLAN_ATTEMPTS defaults dropped in settings refactor

- **Date:** 2026-10-06
- **Pages:** [2026-07-21-rich-markuperror-and-run-attempts](/pages/2026-07-21-rich-markuperror-and-run-attempts.md), [2026-08-04-fix-resolve-agent-truncated-context](/pages/2026-10-06-unify-subprocess-env-on-session-environment.md)
- **Discrepancy:** [2026-07-21-rich-markuperror-and-run-attempts](/pages/2026-07-21-rich-markuperror-and-run-attempts.md) (now carrying the merged max-run-attempts record) claims `MAX_RUN_ATTEMPTS` defaults to 5 (bumped 3→5 in `8ffc53b`, 2026-07-20); [2026-08-04-fix-resolve-agent-truncated-context](/pages/2026-10-06-unify-subprocess-env-on-session-environment.md) claims `MAX_PLAN_ATTEMPTS` defaults to 30. Current `demetra/settings.py:50-51` reads `"run": env_get_int("MAX_RUN_ATTEMPTS", 3)` and `"plan": env_get_int("MAX_PLAN_ATTEMPTS", 10)` — commit `10ea543` (2026-09-28, "Refactor settings, cleanup repo") reset both when moving to the `MAX_ATTEMPTS` dict, with no recorded intent.
- **Checked:** `git log -S 'MAX_RUN_ATTEMPTS'` (only `ab2f40a` default 3, `8ffc53b` 3→5, `10ea543` 5→3), `git log -S 'MAX_PLAN_ATTEMPTS'` (`74e8e3f` default 30, `10ea543` 30→10), current `demetra/settings.py:50-51`. Code archaeology confirms the reset happened but not whether it was intentional tuning or an accidental revert to pre-`8ffc53b` values.
- **Answer:** _(human writes here)_

_Newest first. Entry format:_


<!--
### Q-001 — <short title of the discrepancy>

- **Date:** YYYY-MM-DD
- **Pages:** [<page-a-stem>](/pages/<page-a-stem>.md), [<page-b-stem>](/pages/<page-b-stem>.md)
- **Discrepancy:** <what the pages claim, and how the claims conflict>
- **Checked:** <sources consulted and why they didn't settle it — codebase paths, MCPs, docs>
- **Answer:** _(human writes here)_
-->

## Resolved

### Q-003 — MAX_AGENT_NETWORK_ATTEMPTS: incident logs quote a 10-attempt budget vs the shipped default of 5

- **Date:** 2026-11-09
- **Pages:** [2026-11-06-mnt-298-research-econnreset-root-cause](/pages/2026-11-06-mnt-298-research-econnreset-root-cause.md), [2026-11-06-agent-econnreset-network-investigation](/pages/2026-11-06-agent-econnreset-network-investigation.md), [2026-11-03-mnt-276-econnreset-retry-for-agents](/pages/2026-11-03-mnt-276-econnreset-retry-for-agents.md)
- **Discrepancy:** [2026-11-06-mnt-298-research-econnreset-root-cause](/pages/2026-11-06-mnt-298-research-econnreset-root-cause.md) quotes incident logs `Agent research-agent hit a network error (attempt 1/10 … 7/10); retrying in {2s,4s,8s,…128s}` and describes "exhausting its retry budget", i.e. a budget of 10; [2026-11-06-agent-econnreset-network-investigation](/pages/2026-11-06-agent-econnreset-network-investigation.md) says the budget is "currently 5". Current `demetra/settings.py:61` reads `MAX_AGENT_NETWORK_ATTEMPTS = env_get_int("MAX_AGENT_NETWORK_ATTEMPTS", 5)`, `.env.docker.example` does not set the variable, and `git log -S MAX_AGENT_NETWORK_ATTEMPTS` shows it was introduced by `eeec893` (MNT-276) and never changed.
- **Checked:** `demetra/settings.py:61`, `.env.docker.example`, `demetra/services/agents/opencode.py:734`, `git log -S`. The repo cannot show whether the production environment carried an override of 10 at incident time.
- **Answer:** The two figures are both correct — the repository ships 5 attempts / 1.0 s base, while **production ran with an environment-level override of `MAX_AGENT_NETWORK_ATTEMPTS=10` and `AGENT_NETWORK_BACKOFF_BASE=2`**. The override is visible in the deployment env file (`.env.docker:17-18`, gitignored, hence invisible to `git log` and to `.env.docker.example`) and is confirmed independently by the incident postmortem (`wiki/postmortems/2026-11-09-econnreset-incident-postmortem.md`: “Production ran with an environment-level override of `MAX_AGENT_NETWORK_ATTEMPTS=10`, `AGENT_NETWORK_BACKOFF_BASE=2` (shipped defaults: 5 attempts, 1.0 s base)”), which also records it as “a deliberate environment-level value”.
- **Resolved:** 2026-11-11 — Applied to the three affected pages as consistency notes: the shipped default stays 5 (`demetra/settings.py:61`), the `attempt N/10` logs are explained by the production override, and the `exhausted 5 retries` phrasing in [2026-11-06-agent-econnreset-network-investigation](/pages/2026-11-06-agent-econnreset-network-investigation.md) is marked as the shipped-default view. No code change; the override is documented as commented defaults in `.env.docker.example` (added 2026-11-11).

### Q-001 — Default bump axis after 2026-09-08 rework is ambiguous

- **Date:** 2026-09-11
- **Pages:** [2026-06-25-update-project-version](/archive/2026-06-25-update-project-version.md), [2026-08-21-mnt-176-bump-version-error](/archive/2026-08-21-mnt-176-bump-version-error.md), [2026-09-08-docstring-mcp-search](/pages/2026-09-08-docstring-mcp-search.md)
- **Discrepancy:** [2026-06-25-update-project-version](/archive/2026-06-25-update-project-version.md) and [2026-08-21-mnt-176-bump-version-error](/archive/2026-08-21-mnt-176-bump-version-error.md) claim the auto-bump always increments the minor version; [2026-09-08-docstring-mcp-search](/pages/2026-09-08-docstring-mcp-search.md) reworks `bump_project_version` to `is_major`/`is_minor`/`is_patch` flags with default `is_patch=True` (so `bump_project_version(target_path)` now bumps patch `1.14.1 → 1.14.2`). The service docstring still says "Every feature/bugfix workflow bumps the minor version and the patch component is reset" and the workflow call site `demetra/workflows/build.py:167` still calls with no flag, silently switching the auto-bump from minor to patch. Which axis is intended?
- **Checked:** `demetra/services/runtime/project.py:331` (signature defaults), `demetra/workflows/build.py:167` (bare call), `demetra/services/runtime/project.py:334` docstring text, and all three wiki pages. The code/docstring/call-site drift is explicit in the 2026-09-08 page's "Version bump rework" section, but the intended default was not recorded in the PR.
- **Answer:** Patch default is intentional — commit `dd4f152` (MNT-171 review fixes, 2026-09-11) reworked `bump_project_version` to `is_patch=True` default and updated `tests/test_project.py` to expect `1.14.1 → 1.14.2`; live version `1.17.3` confirms patch increments. Docstring at `project.py:334` is stale.
- **Resolved:** 2026-09-11 — Verified against codebase (`project.py:331`, `build.py:167`, `dd4f152`). Older pages already carry 2026-09-11 consistency notes marking the minor wording as superseded; docstring drift noted in [2026-09-08-docstring-mcp-search](/pages/2026-09-08-docstring-mcp-search.md) and [2026-08-21-mnt-176-bump-version-error](/archive/2026-08-21-mnt-176-bump-version-error.md). No further wiki edits.

_Newest first. Moved here by the Consistency Agent, with a one-line note of what was applied._
