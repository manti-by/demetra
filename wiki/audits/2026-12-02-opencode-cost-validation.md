---
title: OpenCode Cost & Token Accounting Validation (production, 2026-12-02)
date: 2026-12-02
type: investigation
status: reference
session_id: ses_dc7b0a0d6ffeKCUN5d6QMtGNcq
services: [agents/opencode, pricing, persistence/database, api/sessions]
branch: master
tickets: []
tags: [cost, tokens, opencode, pricing, validation, audit, production]
related:
  - 2026-10-16-opencode-v2-session-token-accounting.md
  - 2026-10-25-session-history-cost-and-failure-reasons.md
  - 2026-11-24-mnt-321-external-providers-prices.md
  - 2026-10-25-session-history-per-invocation-rows.md
  - 2026-08-25-mnt-181-total-tokens-counter.md
---

# OpenCode Cost & Token Accounting Validation (production, 2026-12-02)

## TL;DR

Demetra's recorded token accounting was validated against opencode's own API for 25
production sessions and it holds: the cumulative cursor equals opencode's session counters
exactly for 22/25 sessions, and the CLI export Demetra reads is byte-identical to
`GET /api/session/{id}`. The **cost** accounting does not hold: every `opencode-go/*`
session is recorded at **$0**, because opencode v2 reports `cost: 0` for that provider and
Demetra trusts the reported cost for it (`demetra/services/pricing.py:94`) — roughly **$5.3
of unpriced usage in the last 30 days**. For `openrouter` models the recorded cost is a
*listed-price estimate* while opencode's number is the provider's *actual charge* (they
differ by up to 56% per session), and three sessions under-count tokens because the capture
runs before the session finishes flushing its last turns.

---

## Method

Three sources were compared for the 25 most recent `agent_sessions` rows on the production
host (`odin`, Docker Swarm, worker container `demetra_worker`):

| Source | Access |
|---|---|
| Demetra's own rows | `agent_sessions` + `session_history` in the Swarm Postgres |
| opencode HTTP API | `opencode serve` inside the worker container → `GET /api/session/{id}` |
| opencode CLI export | `opencode session export <id>` — exactly what Demetra reads |

The API server was started inside the worker container with `OPENCODE_SERVER_PASSWORD` and
Basic auth (username `opencode`); all probe processes and files were removed afterwards.
The container image pins **opencode 2.4.0** (`Dockerfile:1`); the local machine runs 2.4.3.

---

## What matches

| Check | Result |
|---|---|
| `agent_sessions.cursor_*` tokens vs API `tokens` | **22/25 exact** |
| API session record vs CLI export (`info.tokens` / `info.cost`) | **25/25 identical** |
| `agent_sessions.cursor_cost` vs API `cost` | **25/25 exact** |
| Our rate card vs opencode's cost, `openrouter/deepseek/deepseek-chat` | **exact** (0.2574 / 1.0287 per M reproduces `$0.0119865744`) |
| Sum of per-message `cost` vs session `cost` | **equal** (opencode bills per assistant message) |

So "validate against the API" adds no information beyond the export Demetra already reads —
the export payload *is* the API payload. The delta model in
`demetra/services/persistence/database.py:1794` reconstructs opencode's cumulative counters
faithfully.

---

## Findings

### F1 — `opencode-go` traffic is recorded at $0 (high)

**Evidence.** A fresh probe session inside the production container:

```
opencode-go/deepseek-v4.1-flash   cost = 0.0        (in 5630, out 11, cache read 2688)
openrouter/deepseek/deepseek-chat cost = 0.00320126 (in 11888, out 33)
```

opencode v2 does not price the `opencode-go` provider. The same container's **v1-format**
sessions still carry real costs for it (`deepseek-v4-flash` → 0.038150, 0.079354, …), while
every v2 session (`session_v2` table) is `0.0` — so this is opencode v2 behaviour, not a
stale catalog: the container's `~/.cache/opencode/models.json` (Oct 15) *does* contain
`opencode-go/deepseek-v4-pro → {input: 0.66, output: 1.98, cache_read: 0.022}`.

Demetra then propagates the zero:

**File:** `demetra/services/pricing.py:94`

```python
"opencode-go": "opencode",   # resolve_provider() -> vendor-priced, no rate lookup
```

**File:** `demetra/services/agents/opencode.py:1137-1142`

```python
cost = export.cost if export is not None else None   # 0.0 from opencode
provider = resolve_provider(model=model)
if provider is not None and provider != "opencode":   # opencode-go is skipped here
    price = await get_price(model=model)
```

With no rate card, `record_agent_invocation` falls back to the reported cost delta
(`demetra/services/persistence/database.py:1913-1917`) → `0.0`, and `session_history.price`
is JSON `null` (a JSONB null, not SQL NULL — which is why a `price IS NOT NULL` count still
counts these rows).

**Money impact**, last 30 days, priced with opencode's own models.dev catalog:

| Model | Sessions | Recorded | Catalog estimate |
|---|---|---|---|
| `opencode-go/deepseek-v4-pro` | 14 | $0.00 | $2.01 |
| `opencode-go/deepseek-v4.1-flash` | 10 | $0.00 | $2.24 |
| `opencode-go/minimax-m3` | 6 | $0.00 | $1.08 |
| | | **$0.00** | **≈ $5.33** |

**Latent variant of the same bug:** the container's derived `opencode.json` defines a custom
`minimax` provider (`MiniMax-M3`, `MiniMax-M3.1-Flash`) with **no `cost` metadata**, so those
sessions report `0` too; and Demetra's own card cannot rescue them because
`MINIMAX_PRICES` is keyed `"m3"` / `"m3.1-flash"` while `_model_id("minimax/MiniMax-M3")`
yields `"minimax-m3"` (`demetra/services/pricing.py:26,102-113`) — no key match.

**Fix.** Stop treating `opencode-go` as vendor-priced: resolve a models.dev-backed rate card
(same shape as the existing OpenRouter path) and use it whenever the reported cost is `0`.
Also align the `MINIMAX_PRICES` keys with the model ids the CLI actually reports.

### F2 — per-invocation cost is an estimate, opencode's is the actual charge (medium)

For `openrouter/z-ai/glm-5.3` the recorded cost and opencode's number disagree per session:

| Session | Our recorded | opencode reported | Δ |
|---|---|---|---|
| `ses_dc7b3afa6ffeWoBFm230USLBiT` | $0.099011 | $0.164708 | −40% |
| `ses_dcd748df3ffetv4zXHEj0TkxhR` | $0.095814 | $0.219010 | −56% |
| `ses_dcd7e2d87ffeV6PP95mDmCu2UM` | $0.203174 | $0.202863 | +0.2% |

Least squares over opencode's per-message data recovers an *effective* rate card that
changes between sessions of the same model — 0.56 / 1.81 / 1.81 / 0.10 per M on one session,
0.0697 / 1.42 / 1.26 / 0.070 on another — while our card is the flat listed price
(0.0697 / 1.4 / 0.0689). Conclusion: opencode's number is the provider's actual per-request
charge (OpenRouter routes to different upstreams with different prices), not
`listed price × tokens`. For `deepseek/deepseek-chat`, where the upstream price is flat,
our card reproduces opencode's number exactly.

Note the storage consequence: for openrouter models the *vendor's* actual charge only lands
in `agent_sessions.cursor_cost` (the last observed cumulative), while
`session_history.cost` — the number the UI shows per invocation — is our estimate.

**Fix.** Prefer opencode's reported cost when it is `> 0` (it is the amount charged), keep
the rate card as the fallback and as the estimate, and record both so the UI can label
"billed" vs "estimated".

### F3 — token capture races the session's last turns (medium)

Three of the 25 sessions under-count, all of them `build` / `review_fixes`:

| Session | Recorded (i / o / r / cache-read) | opencode now |
|---|---|---|
| `ses_dc7b3541effeo3YgHyFMljWFlz` (build, fork) | 250,855 / 16,756 / 17,526 / 9,257,984 | 282,354 / 26,354 / 28,992 / 16,744,576 |
| `ses_dc7ddd96effe4pe1C8jO0WpPo0` (build, fork) | 184,303 / 28,958 / 32,694 / 11,643,136 | 225,997 / 37,655 / 51,919 / 16,810,624 |
| `ses_dca16a0ddffe12ire0JfmfDXKo` (review_fixes) | 559,645 / 61,930 / 31,169 / 49,400,448 | 560,266 / 62,064 / 31,277 / 49,643,008 |

The capture runs immediately after the agent CLI exits
(`demetra/workflows/build.py:154` → `capture_agent_session` →
`get_opencode_session_export`, `demetra/services/agents/opencode.py:1203`), but the session
keeps accruing afterwards, so the snapshot is taken mid-flight — up to **−11% input** and
**−45% cache-read tokens** on a build step.

**Fix.** Wait for the session to go idle before exporting (the v2 API exposes
`Session.Info.time.busy` / `time.idle` and a `session.idle` event), or re-export until the
counters stop changing.

---

## Ruled out

- **Not a delta-model bug.** The sum of per-invocation deltas equals the cursor, and the
  cursor equals opencode's counters (22/25 exact).
- **Not the models.dev cache.** The container's cached catalog contains the `opencode-go`
  cards; opencode simply does not use them for that provider in v2.
- **Not an opencode version difference.** Local opencode 2.4.3 also reports `0.0` for v2
  `opencode-go` sessions (`session_v2` rows) — the difference is the v1 → v2 session format.
- **Not a `variant` effect.** Sessions with `variant: "default"` are priced to zero too.
- **Not an API-vs-export discrepancy.** 25/25 sessions: identical payload.

---

## Recommendations

1. **Price `opencode-go` (and any provider that reports `0`) from a rate card** —
   `demetra/services/pricing.py`: add a models.dev-backed lookup alongside the OpenRouter
   path and use it when `export.cost` is `0`. Closes the ≈ $5.33 / 30 days gap (F1).
2. **Prefer the vendor's number when it is non-zero** — `record_agent_invocation` should
   store opencode's reported delta as the billed cost and keep the rate-card value as the
   estimate, with the two distinguishable in the UI (F2).
3. **Capture after the session is idle** — poll the API/exports until the counters stabilise
   before snapshotting, so build and review_fixes steps stop under-reporting (F3).
4. **Fix the `MINIMAX_PRICES` key mismatch** (`"m3"` vs `"minimax-m3"`) so the custom
   `minimax` provider in the derived `opencode.json` can be priced locally (F1).

---

## Reproduction

```bash
# 1. production rows (recent sessions with their cursors and invocation sums)
ssh odin 'P=$(docker ps --filter name=demetra_postgres -q | head -1);
  docker exec "$P" psql -U demetra -d demetra --csv -c "
  SELECT s.session_id, s.model, s.cursor_input, s.cursor_output, s.cursor_reasoning,
         s.cursor_cache_read, s.cursor_cost, COUNT(h.id), SUM(h.cost)
    FROM agent_sessions s LEFT JOIN session_history h ON h.agent_session_id = s.id
   GROUP BY s.id ORDER BY s.updated_at DESC LIMIT 25"'

# 2. opencode's own numbers for the same sessions (inside the worker container)
docker exec -e OPENCODE_SERVER_PASSWORD=probe <worker> sh -lc \
  'OPENCODE_SERVER_PASSWORD=probe nohup opencode serve --port 4400 >/tmp/oc.log 2>&1 & sleep 8'
docker exec <worker> python3 -c "urllib GET http://127.0.0.1:4400/api/session/<id> (Basic opencode:<pw>)"
docker exec <worker> sh -lc 'opencode session export <id>'   # identical payload

# 3. opencode's own price cards (no API needed)
docker exec <worker> sh -lc 'cat ~/.cache/opencode/models.json'   # models.dev catalog
```

---

## Follow-ups

- Decide the cost precedence (billed vs estimated) before touching the UI — it changes what
  `session_history.cost` means for openrouter models.
- Two of the three lagging sessions are forks (`fork_of` set); confirm whether a fork's
  counters include the inherited parent turns before treating F3 as purely a timing issue.
- The `price` column stores JSON `null` for rate-card-less rows, which makes
  `price IS NOT NULL` an unreliable "has a price card" filter in ad-hoc queries.

## References

- Related: [2026-10-16-opencode-v2-session-token-accounting](/pages/2026-10-16-opencode-v2-session-token-accounting.md)
- Related: [2026-10-25-session-history-cost-and-failure-reasons](/pages/2026-10-25-session-history-cost-and-failure-reasons.md)
- Related: [2026-11-24-mnt-321-external-providers-prices](/pages/2026-11-24-mnt-321-external-providers-prices.md)
- Related: [2026-10-25-session-history-per-invocation-rows](/pages/2026-10-25-session-history-per-invocation-rows.md)
- Related: [2026-08-25-mnt-181-total-tokens-counter](/pages/2026-08-25-mnt-181-total-tokens-counter.md)
- Prior audit: [2026-07-23-session-tokens/RESULT.md](2026-07-23-session-tokens/RESULT.md)
  (same directory, not part of the `/pages/` + `/archive/` bundle)
