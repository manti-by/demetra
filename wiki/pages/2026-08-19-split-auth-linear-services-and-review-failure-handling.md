---
title: Split auth/linear services into subpackages + review-failure handling
generated: {by: demetra, at: '2026-08-19T00:00:00Z'}
description: 'Records the MNT-170 follow-up splitting the auth/linear monolithic facades into per-concern submodules and deleting the sys.meta_path relocation shim, plus making summarize_review/generate_pr_description raise typed ReviewError/PrDescriptionError to Awaiting Input; outcome: 83 + 72 tests passed and the shim is gone, though later refactors moved config resolution into SessionEnvironment.'
type: implementation
status: stable
session_id: '-'
services: [auth, linear, tools, llm, workflows, graphql, api, database, wiki, runtime, validation, react]
branch: feature/mnt-170-migrate-workflow-env-vars-to-projectuser-env-layers
tickets: [MNT-170, MNT-103, MNT-34, MNT-60]
tags: [refactor, subpackage, facade, exceptions, review, pr-description, openrouter, linear, comments, research, oauth, tokens, graphql, code-review, auth, cookies, transactions, wiki, validate, env, react, coderabbit, jwt, password-reset]
related: [2026-08-07-split-wiki-service-into-subpackage.md, 2026-08-05-pr-creation-failure-handler.md, 2026-08-06-allowlist-review-fixes.md, 2026-08-18-migrate-llm-groq-to-openrouter.md, 2026-09-16-mnt-205-revise-merged-environment.md, 2026-10-08-llm-authored-wiki-pages.md, 2026-06-09-check-linear-ticket-text.md, 2026-08-09-apply-code-review-findings.md, 2026-08-09-apply-pr75-coderabbit-findings.md]
---

# Split auth/linear services into subpackages + review-failure handling

## TL;DR

On the MNT-170 branch (merged via PR #80, 2026-08-19), the `auth` and `linear` monolithic facades were split into per-concern submodules behind `__init__.py` facades and the `sys.meta_path` relocation shim was deleted from `demetra/services/__init__.py`. In parallel, `summarize_review`/`generate_pr_description` now raise typed `ReviewError`/`PrDescriptionError` → `Awaiting Input` with a `review_failed` template instead of silently returning `[]`/`""`. 83 + 72 tests pass.

## Overview

Branch `59637b4` did the env-layers migration; this session staged the follow-up cleanup: service splits plus the review-failure error path.

## Auth split

`demetra/services/auth/__init__.py` (~450 lines) → facade re-exporting via `__all__` to three modules:

- `demetra/services/auth/jwt.py` — `create_jwt_token`, `verify_jwt_token`
- `demetra/services/auth/oauth.py` — `get_github_auth_url`, `exchange_code_for_token`, `get_github_user`
- `demetra/services/auth/sessions.py` — `get_or_create_user`, `authenticate_user`, `signup_with_password`, `login_with_password`, `logout`, `get_current_user`, `get_current_user_dep`, `has_permission`, `reset_password`, `reset_password_cli`

Submodules read shared state via `import demetra.services.auth as service` (`service.JWT`, `service.get_transaction`, etc.) so facade monkeypatches still hold. Heavy imports (`sqlalchemy`, `tui`) kept local to break cycles.

## Linear split

`demetra/services/linear/__init__.py` → facade delegating to:

- `demetra/services/linear/config.py` — `get_linear_config_value`
- `demetra/services/linear/mutations.py` — `update_ticket_status`, `post_comment`, `linear_cleanup`, `create_linear_ticket`
- `demetra/services/linear/tasks.py` — `get_linked_projects`, `extract_comments`, `extract_labels`, `get_todo_issues`, `get_linear_task_by_id`, `get_linear_task`

Same `import demetra.services.linear as service` pattern.

## Relocation shim removal

`demetra/services/__init__.py` — deleted `_RelocatedFinder`/`_RelocatedLoader` (`sys.meta_path`) that served legacy flat imports (`demetra.services.git`, `demetra.services.groq`). Now a plain marker package. Completes migration begun in [2026-08-07-split-wiki-service-into-subpackage](/archive/2026-08-07-split-wiki-service-into-subpackage.md) and the `vcs`/`agents`/`llm`/`persistence` splits.

## Tools registry

`demetra/tools/registry.py` extracted from `demetra/tools/__init__.py` — aggregating `list_tools`/`call_tool` moved verbatim; package `__init__` now only re-exports. No behaviour change.

## Review/PR-description typed failures

Previously `summarize_review` → `[]` and `generate_pr_description` → `""` on LLM failure, silently passing review / empty PR body.

- `demetra/library/exceptions.py` — added `ReviewError(DemetraError)` and `PrDescriptionError(DemetraError)`
- `demetra/services/llm/openrouter.py` — `summarize_review` raises `ReviewError("Failed to summarize the review")`, `generate_pr_description` raises `PrDescriptionError(...)`
- `demetra/workflows/cleanup.py` — `commit_and_push` catches `PrDescriptionError` → re-raises `PullRequestError`
- `demetra/workflows/failure.py` — `process_pr_failure` generalized from `PullRequestError`-only to `DemetraError`; `ReviewError` posts `review_failed` template (`review-failure` label), else `pr_creation_failed` (`PR-creation-failure` label); both move to `Awaiting Input`
- `demetra/templates/review_failed.md` — new template
- `main.py` — added `except ReviewError` → `process_pr_failure` with `awaiting_input` (mirrors [2026-08-05-pr-creation-failure-handler](/archive/2026-08-05-pr-creation-failure-handler.md))

## Test Results

```
83 passed in 1.60s   # test_failure, test_openrouter, test_entrypoints, test_workflows
72 passed in 1.93s   # test_linear, test_auth
```

New coverage: `test_openrouter` (ReviewError/PrDescriptionError on LLM failure), `test_failure` (`review_failed` comment → Awaiting Input), `test_entrypoints` (ReviewError delegation), `test_workflows` (review propagation, PR-description failure).

## Consistency note (2026-08-23)

Merged to `master` via PR #80. `render.py` TODO at `demetra/services/wiki/render.py:57` still present. Allowlist now at `demetra/services/auth/allowlist.py` (see [2026-08-06-allowlist-review-fixes](/pages/2026-08-06-allowlist-review-fixes.md)).

> **Correction (2026-10-26, Consistency Agent):** the `render.py` TODO was removed with the deterministic wiki scaffold in `8ef18b1` (`Drop deterministic wiki creation`, 2026-10-09) — no `TODO` remains under `demetra/services/wiki/`. See [2026-10-08-llm-authored-wiki-pages](/pages/2026-10-08-llm-authored-wiki-pages.md).

## Source — [2026-06-09-check-linear-ticket-text](/archive/2026-06-09-check-linear-ticket-text.md)

MNT-103 (2026-06-09): validated the GraphQL shape behind `LinearTask.text` and shipped the renderer it supported (state filter, branch/labels on the issue list, richer comment rendering). The durable contract is narrower than that rendering: `LinearTask.comments` is a `list[str]` of comment **bodies** — `extract_comments` (`demetra/services/linear/tasks.py:30-45`) uses `resolvedAt` only to skip resolved threads and drops timestamps/authors, while the query still selects them (`demetra/queries/get_all_issues.gql:29,32-34`). Plan questions are still posted one comment per question.

## Source — [Apply code-review findings — auth, transactions, validate, wiki](/archive/2026-08-09-apply-code-review-findings.md)

Durable fixes from the post-refactor review (v1.16.3): `authFetch` always sends `credentials: 'include'` (dropping it silently broke cross-origin auth cookies); `env_get_int` rejects negatives (a negative timeout killed every subprocess); the validate agent counts only `^Plan step \d+:` lines as missing; `get_transaction()` issues explicit BEGIN/COMMIT/ROLLBACK because the engine is AUTOCOMMIT and `session.begin()` is a no-op there (`reset_password`/`delete_project` use it); wiki dedup requires a shared ticket (case-insensitive) or identical normalized title, not similarity alone; revalidation changed-files uses `git status --porcelain=v1 -z` scoped to `wiki/` + `AGENTS.md`, consuming the second NUL record for renames. Originally decided in [Apply code-review findings — auth, transactions, validate, wiki](/archive/2026-08-09-apply-code-review-findings.md) on 2026-08-09.

## Source — [Apply CodeRabbit findings — PR #75 password reset, Request fetch, env_get_int](/archive/2026-08-09-apply-pr75-coderabbit-findings.md)

Versioned JWTs close the post-reset token race: `users.password_version` and `jwt_tokens.password_version` (migration `a4b5c6d7e8f9`, both `server_default=1`) — a password update bumps the user version atomically and verification rejects tokens minted under an older version, including sessions created after the reset snapshot but before its transaction. On asyncpg, fetch-then-insert beats `INSERT ... SELECT` with a doubled bind parameter (`AmbiguousParameterError`). `authFetch` also derives its method/trusted-origin check from a `Request` input, not only from `init` (PR #75). Originally decided in [Apply CodeRabbit findings — PR #75 password reset, Request fetch, env_get_int](/archive/2026-08-09-apply-pr75-coderabbit-findings.md) on 2026-08-09.

## Follow-ups

- ~~Complete MNT-170 review gates before commit~~ **Done** — merged via PR #80.
- Confirm whether `demetra/services/wiki/render.py` `# TODO: Add template and render` is deliberate or leftover. *(Resolved 2026-10-26: removed with the deterministic scaffold in `8ef18b1`; see the note above.)*

> **Consistency fix (2026-09-18, Consistency Agent):** Mirrored body links into `related:` frontmatter.

## References

- Related: [2026-08-07-split-wiki-service-into-subpackage](/archive/2026-08-07-split-wiki-service-into-subpackage.md), [2026-08-18-migrate-llm-groq-to-openrouter](/pages/2026-08-18-migrate-llm-groq-to-openrouter.md), [2026-08-05-pr-creation-failure-handler](/archive/2026-08-05-pr-creation-failure-handler.md), [2026-08-06-allowlist-review-fixes](/pages/2026-08-06-allowlist-review-fixes.md)
- External: [MNT-170](https://linear.app/mnt/issue/MNT-170/migrate-workflow-env-vars-to-projectuser-env-layers)

> **Status update (2026-09-16, MNT-205):** `demetra/services/linear/config.py`
> (`get_linear_config_value`) and `demetra/services/llm/config.py`
> (`get_openrouter_config`) were deleted; resolution moved to
> `SessionEnvironment` / `context.environment`. See
> [2026-09-16-mnt-205-revise-merged-environment](/pages/2026-09-16-mnt-205-revise-merged-environment.md).

> **Consistency note (2026-11-11, Consistency Agent):** `demetra/services/linear/config.py` was deleted (its `get_linear_config_value` was replaced by `SessionEnvironment.linear_state`); the `linear/` package is now `graphql.py`, `mutations.py`, `oauth.py`, `tasks.py`. The `auth/` package likewise grew `allowlist.py`, `copy.py`, `passwords.py` and `waitlist.py` beyond the three modules listed above.
