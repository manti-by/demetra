---
title: Local-first assets — self-hosting the Google Fonts (CH-27)
generated: {by: demetra, at: '2026-12-24T09:20:00Z'}
description: One-off timing of the font chain the React app used to load from Google Fonts versus the same files served from react/dist, recorded while vendoring 16 woff2 subsets into the repo; the two cross-origin requests that cost 260-780 ms each are gone and the local files answer in about 1 ms.
type: investigation
status: stable
session_id: ses_d58b29340ffeWs4BcGa2hlOaAN
services: [react, configs, nginx]
branch: ch-27-local-first
tickets: [CH-27]
tags: [fonts, performance, local-first, nginx, react, vite, audit]
related: [2026-11-15-session-history-blocks-and-ui-deploy.md, 2026-12-03-rq-dashboard-dark-theme.md, 2026-08-03-favicon-set-and-react-html.md]
---

# Local-first assets — self-hosting the Google Fonts (CH-27)

## TL;DR

`react/index.html` linked a Google Fonts stylesheet for Cormorant Garamond and
JetBrains Mono, so every cold page load made two cross-origin requests
(`fonts.googleapis.com` then `fonts.gstatic.com`) and kept a render-blocking
stylesheet on the critical path. The 16 woff2 subsets Google served are now
vendored under `react/src/assets/fonts/` and declared in `react/src/fonts.css`,
which Vite bundles into `react/dist/assets/` — the directory the existing nginx
`location /assets/` already serves with `expires max`, so the only nginx edit was
adding `webmanifest` to its extension allowlist. Measured over five fresh requests each: the external stylesheet
cost 263 ms and the latin woff2 288 ms, while the local index.html, CSS bundle
and the same woff2 answered in about 1 ms each on loopback. The figures below
are one-off measurements from the build container, not a CI benchmark.

---

## What changed

- `react/src/assets/fonts/` — 16 woff2 files (271,648 bytes) plus a `README.md`
  recording source URL, fetch date and the SIL OFL 1.1 licence.
- `react/src/fonts.css` — the `@font-face` rules Google served, with `src`
  rewritten to `./assets/fonts/<name>.woff2`; subsets, `unicode-range` and
  `font-display: swap` unchanged.
- `react/src/main.tsx` — imports `./fonts.css` before `./index.css`.
- `react/index.html` — the two `preconnect` hints and the `css2` stylesheet
  `<link>` removed; favicon, manifest and theme-color links untouched.
- `react/vite.config.ts` — `build.assetsInlineLimit: 0`, so every font is
  emitted into `react/dist/assets/` instead of the 1.6 KB subset being inlined
  as a base64 data URI.
- `configs/nginx.conf` — `location /assets/` already aliases `react/dist/assets/`
  and its extension regex already lists `woff2`, so the only change was adding
  `webmanifest` to that whitelist, covering every asset extension the repo ships.

## Method

Two scripts, both run once from the repo checkout during the build:

- `fetch_fonts.py` — fetches the css2 stylesheet with a Chrome user agent
  (without one Google returns ttf, not woff2), downloads each unique
  `fonts.gstatic.com` URL and rewrites the `src` URLs.
- `measure_assets.py` — times each request with `time.perf_counter()` on a
  fresh connection (no keep-alive, mirroring a first visit), five repetitions
  per URL, reporting the median. The local leg serves `react/dist` through
  `vite preview` on `127.0.0.1:3000`.

Environment: the build container, no browser available. The local leg is
loopback, so it measures the request handling and not the real network path —
the transferable result is the removal of two cross-origin DNS+TLS handshakes
and one render-blocking external stylesheet, not the 1 ms loopback number.

## Results

External chain (before) — what a cold load fetched from Google:

- `fonts.googleapis.com` stylesheet — 11,120 bytes, median 263.34 ms.
- `fonts.gstatic.com` JetBrains Mono latin woff2 — 31,432 bytes, median 287.98 ms.
- Two origins, two sequential requests: the woff2 URL is only discoverable
  after the stylesheet has been parsed, so the cost adds up to roughly 551 ms
  before the mono font can start rendering.

Local chain (after) — the same resources from `react/dist`:

- `/` (`index.html`) — 796 bytes, median 1.04 ms.
- CSS bundle (`/assets/index-DV3OXg7k.css`, 53,663 bytes, includes the
  `@font-face` block) — median 1.72 ms.
- `/assets/jetbrains-mono-normal-latin-6fWv1k7M.woff2` — 31,432 bytes, median
  1.12 ms.
- 0 external origins. In production nginx answers these from
  `/home/manti/www/demetra/react/dist/assets/` with `expires max`, so repeat
  visits fetch no bytes at all.

Variance: the external numbers move run to run — a second run measured the
stylesheet at 261.43 ms and the woff2 at 778.47 ms — which is itself part of
the argument against depending on a third party for a first paint asset. The
local numbers stayed between 0.8 and 1.7 ms across runs.

## Notes on the vendored set

- Weights 400 and 600 (Cormorant Garamond) and 400/500 (JetBrains Mono) share
  one variable-font file per subset, so the 27 `@font-face` blocks map onto 16
  files.
- Cormorant Garamond is referenced by no CSS rule today (`--font-ui` in
  `react/src/index.css` is a Helvetica stack, only `--font-mono` names
  "JetBrains Mono"). It is kept for parity with what the page requested before;
  `unicode-range` means a browser downloads nothing for it unless a rule starts
  using it.
- Only the latin subset is fetched on a normal page load; the other 15 files
  stay in the repo for the scripts and characters their `unicode-range` covers
  (Cyrillic, Greek, Vietnamese, latin-ext).
- Post-build check: `react/dist/index.html` contains no `fonts.googleapis.com`
  or `fonts.gstatic.com`, `react/dist/assets/` holds all 16 `.woff2` files, and
  the CSS bundle contains no `base64` payload.

## What stays external

- `/rq/` (rq-dashboard) — its templates only link out with `<a href>`; all
  scripts and styles are served from the container's own static directory, and
  the theme stylesheet is nginx-served (`configs/rq-theme.css`).
- `wiki/audits/workflow-state-machine.html` still pulls mermaid from
  `cdn.jsdelivr.net`. It is a wiki artifact that nginx never serves, so it is
  not on the app's page load path.
- Images in user-supplied markdown rendered by
  `react/src/components/MarkdownContent.tsx` are content, not app assets.

## Reproducing

- `python3 wiki/audits/2026-12-24-local-first-assets/fetch_fonts.py` — re-vendor
  the fonts and regenerate `react/src/fonts.css`.
- `cd react && bun install --frozen-lockfile && bun run build`, then
  `python3 wiki/audits/2026-12-24-local-first-assets/measure_assets.py` — repeat
  the timing. Both scripts are one-off tooling; neither is wired into CI or the
  Makefile.

## Follow-ups

- Verify on the host after deploy that `HEAD https://demetra.manti.by/assets/<font>.woff2`
  returns a font content type and the `/assets/` `Cache-Control`; that depends
  on the host nginx `mime.types` carrying a `woff2` entry, which is outside this
  repo.
- Optional: drop Cormorant Garamond entirely if no rule is going to use it, or
  wire it into the heading stack where it was presumably intended.
- Optional: trim the vendored set to latin and latin-ext only if Cyrillic,
  Greek and Vietnamese subsetting is not wanted in the repo.
- If `wiki/audits/workflow-state-machine.html` is ever published, vendor its
  mermaid script too.
