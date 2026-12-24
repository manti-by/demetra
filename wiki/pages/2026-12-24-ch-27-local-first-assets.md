---
title: 'CH-27: Local first'
generated: {by: demetra, at: '2026-12-24T00:00:00Z'}
description: The session implemented local-first assets by vendoring Google Fonts into the repository, resulting in significant speed improvements with local requests taking ~1 ms compared to ~275 ms for external requests.
type: implementation
status: stable
session_id: ses_d58b29340ffeWs4BcGa2hlOaAN
services: [nginx, pyproject, index, README, cormorant-garamond-italic-cyrillic-ext, cormorant-garamond-italic-cyrillic, cormorant-garamond-italic-latin-ext, cormorant-garamond-italic-latin, cormorant-garamond-italic-vietnamese, cormorant-garamond-normal-cyrillic-ext, cormorant-garamond-normal-cyrillic, cormorant-garamond-normal-latin-ext, cormorant-garamond-normal-latin, cormorant-garamond-normal-vietnamese, jetbrains-mono-normal-cyrillic-ext, jetbrains-mono-normal-cyrillic, jetbrains-mono-normal-greek, jetbrains-mono-normal-latin-ext, jetbrains-mono-normal-latin, jetbrains-mono-normal-vietnamese, fonts, main, vite.config, test_local_first_assets, test_nginx_config, uv, INDEX, REPORT, fetch_fonts, measure_assets, 2026-12-24-ch-27-local-first-assets]
branch: ch-27-local-first
tickets: [CH-27]
tags: [wiki, frontend, enhancement]
related: [2026-11-15-session-history-blocks-and-ui-deploy.md, 2026-12-03-rq-dashboard-dark-theme.md, 2026-08-03-favicon-set-and-react-html.md]
---

# CH-27: Local first

## TL;DR

This session implemented local-first assets by vendoring Google Fonts into the repository. The 16 woff2 subsets for Cormorant Garamond and JetBrains Mono were downloaded into `react/src/assets/fonts/`, declared in `react/src/fonts.css`, and imported from `react/src/main.tsx`. Vite emits them into `react/dist/assets/`, where the existing nginx `location /assets/` block serves them. The only nginx change was adding `webmanifest` to its extension whitelist. A one-off timing audit showed significant speed improvements, with external requests taking ~275 ms versus ~1 ms locally.

## Overview

Google Fonts was the only external resource the app loaded at runtime. Two approaches were considered: copying the files into `react/public/fonts/` or importing them from CSS so Vite emits them into `react/dist/assets/`. The latter was chosen because `/assets/` is the only nginx location with long-lived cache headers and already whitelists `woff2`.

## Step 1 — Vendor the fonts

**File:** `wiki/audits/2026-12-24-local-first-assets/fetch_fonts.py`

A one-off script fetched the css2 stylesheet with a Chrome user agent (required for woff2), parsed the subset comments, downloaded each unique `fonts.gstatic.com` URL into `react/src/assets/fonts/<family>-<style>-<subset>.woff2`, and rewrote the stylesheet with local URLs. The 27 `@font-face` blocks map onto 16 files (271,648 bytes), keeping subset comments, `unicode-range`, and `font-display: swap` unchanged.

**File:** `react/src/assets/fonts/README.md`

Records the source URL, fetch date, and SIL Open Font License 1.1 for both families.

## Step 2 — Load the stylesheet instead of the CDN link

**File:** `react/src/main.tsx:3**

```tsx
import './fonts.css'
```

The Google Fonts CDN link was removed from `react/index.html`, and `fonts.css` is now imported directly in `main.tsx`.

## Step 3 — Update nginx config

**File:** `configs/nginx.conf:16**

```nginx
if ($request_filename ~ "^.*/(.+\.(jpe?g|png|svg|avif|js|css|webm|mp4|pdf|ico|woff|woff2|json|webmanifest))$") {
```

The nginx config was updated to include `webmanifest` in its extension whitelist, ensuring all shipped asset types are covered.

## Test Results

**File:** `wiki/audits/2026-12-24-local-first-assets/REPORT.md**

The one-off timing audit measured 263 ms for the external stylesheet and 288 ms for the latin woff2 against about 1 ms per request on loopback.

## Follow-ups

- None

## References

- Related: [2026-11-15-session-history-blocks-and-ui-deploy](/pages/2026-11-15-session-history-blocks-and-ui-deploy.md)
- Related: [2026-12-03-rq-dashboard-dark-theme](/pages/2026-12-03-rq-dashboard-dark-theme.md)
- Related: [2026-08-03-favicon-set-and-react-html](/pages/2026-08-03-favicon-set-and-react-html.md)
