---
title: A dark theme for the RQ dashboard, applied by nginx
generated: {by: demetra, at: '2026-12-03T08:10:00Z'}
description: The RQ dashboard keeps its stock Bootstrap 4 markup; nginx injects a stylesheet into the dashboard HTML with sub_filter and serves it from the checkout, so the theme is one CSS file and no dashboard change.
type: implementation
status: stable
session_id: ses_dc514d4a0ffe5MzeqI1OkjGDzE
services: [configs, nginx, rq-dashboard]
branch: '-'
tickets: []
tags: [nginx, rq-dashboard, dark-theme, css, sub-filter, bootstrap, infrastructure]
related: [2026-08-10-docker-compose-deploy.md, 2026-12-02-swarm-rolling-deploy-replaces-blue-green.md]
---

# A dark theme for the RQ dashboard, applied by nginx

## TL;DR

The RQ dashboard now renders dark without a single change to the dashboard itself: nginx injects a `<link>` to `configs/rq-theme.css` into the dashboard HTML with `sub_filter` and serves that file straight from the checkout at `/rq/theme.css`. Bootstrap 4.6.2 has no dark mode, so the stylesheet is a set of overrides on top of the dashboard's own `main.css`; the palette lives in CSS custom properties, so a restyle is a one-line edit and a browser reload. No image rebuild, no container restart, no upstream patch to re-apply on the next rq-dashboard upgrade.

---

## Overview

The dashboard runs as the `rq-dashboard` service of the Swarm stack (`docker-stack.yaml:194`) and is reached through the `/rq/` location of the host nginx (`configs/nginx.conf`), which proxies to `127.0.0.1:9181`. rq-dashboard 0.9.0 is pinned in `pyproject.toml:36`.

Three routes to a dark theme were available:

- **Patch the dashboard's templates.** The most invasive: the change lives in the image, is lost on every `rq-dashboard` upgrade, and needs a rebuild to land.
- **Configure Flask.** rq-dashboard's `RQ_DASHBOARD_SETTINGS` env var only reaches `app.config` (`rq_dashboard/cli.py:35`); the blueprint's `template_folder` and `static_folder` are fixed at import (`rq_dashboard/web.py:63`), so there is no hook for a custom base template.
- **Rewrite the HTML in the reverse proxy.** nginx already sits in front of the dashboard, so it can inject the stylesheet itself.

The third wins on maintenance: the dashboard stays a stock upstream dependency, and the theme is a file in the repository that the deploy's `git pull` already puts on the host.

## Step 1 — Serve the stylesheet from the checkout

**File:** `configs/nginx.conf`

```nginx
location = /rq/theme.css {
    alias /home/manti/www/demetra/configs/rq-theme.css;
    access_log off;
    expires -1;
    types { }
    default_type text/css;
}
```

The exact-match location wins over the `/rq/` prefix, so the file is never proxied to the dashboard. `types { }` plus `default_type text/css` makes the location self-contained — it does not depend on the host's `mime.types` including a `.css` mapping, and without it a missing mapping would serve the stylesheet as `text/plain`, which the browser then refuses to apply. `expires -1` sends `Cache-Control: no-cache`, so nginx revalidates with the `ETag`/`Last-Modified` it already computes: a 304 on an unchanged file, and a fresh one the moment the CSS is edited.

The path assumes the host checkout, the same assumption the rest of the file already makes (`include /home/manti/www/demetra/configs/proxy.params`, `root /home/manti/www/demetra/react/dist`).

## Step 2 — Inject it into the dashboard HTML

**File:** `configs/nginx.conf`

```nginx
location /rq/ {
    include /home/manti/www/demetra/configs/proxy.params;
    proxy_pass http://127.0.0.1:9181;

    proxy_set_header Accept-Encoding "";

    sub_filter_once on;
    sub_filter '</head>' '<link rel="stylesheet" href="/rq/theme.css">';
}
```

`Accept-Encoding` is cleared so the upstream body is plain text: `sub_filter` cannot rewrite a gzipped response, and the module does not decompress it.

The module's default `sub_filter_types` is `text/html`, which is exactly the wanted scope — the dashboard's JSON data endpoints and its own static CSS/JS pass through untouched. Listing `text/html` explicitly was tried first and dropped: nginx warns `duplicate MIME type "text/html"` because it is already the default.

The injection point is the `</head>` of `rq_dashboard/base.html:12`, which puts the link *after* the dashboard's `main.css` — the theme must come later in the cascade to win. If a future dashboard release drops that tag the filter becomes a no-op and the page simply stays light; the failure mode is cosmetic and silent.

**Requires `ngx_http_sub_module`** — `nginx -V 2>&1 | grep sub_module` on the host.

## Step 3 — The stylesheet

**File:** `configs/rq-theme.css`

Bootstrap 4.6.2 has no dark mode, so the theme overrides what the dashboard actually renders. The selectors were read off the installed package rather than guessed:

- `rq_dashboard/main.css` (the dashboard's own stylesheet): `body`, `.container`, `.section`, `table, table tr, table tr td` (`background-color: snow`), `h1`/`h2`/`h3` (`steelblue`), `pre.exc_info` (`lightgoldenrodyellow`), `table tr.failed td`, `.description-scroll` (`background: white`), `#navbar-dashboard` (`#ececec`), `.footer-text`.
- The templates: `.navbar-light`, `.table.table-bordered`, `.thead-light`, `.form-control`, `.custom-select`, `.input-group-text`, `.btn-outline-danger`/`-success`/`-warning`, `.pagination`/`.page-link`, `.modal-content`, `.alert-danger`, `td.failed`.

Palette tokens are declared once on `:root`:

```css
:root {
    --rq-bg: #0f1319;
    --rq-panel: #171d26;
    --rq-text: #d7dee9;
    --rq-accent: #74a9f8;
    ...
}
```

Two upstream quirks were fixed in passing: `table tr.failed td` in `main.css` never fires on the queues page, because the template puts the `failed` class on the `<td>` itself (`rq_dashboard/queues.html`), so failed counts now get the danger colour; and the Bootstrap `.custom-select` chevron is a dark SVG that vanishes on a dark background, so it is replaced with a muted one.

## Test Results

**File:** `tests/test_nginx_config.py`

Four tests guard the wiring: the stylesheet is served from the checkout and never proxied, the `/rq/` location injects the link and does not narrow `sub_filter_types`, `Accept-Encoding` is cleared, and the palette tokens exist.

```
4 passed in 0.27s
```

The config was also validated end to end against the real dashboard: rq-dashboard 0.9.0 on `127.0.0.1:9181` with `--url-prefix /rq`, a throwaway Redis, and nginx 1.31.9 with the patched config on port 8443.

- `nginx -t` — *syntax is ok*, *test is successful* (the only warning is the pre-existing `listen ... http2` deprecation).
- `GET /rq/` — the link is injected after `main.css`:
  ```html
  <link href="/rq/static/css/main.css" rel="stylesheet">
  <link rel="stylesheet" href="/rq/theme.css">
  ```
- `GET /rq/theme.css` — `200`, `Content-Type: text/css`, `Cache-Control: no-cache`.
- `GET /rq/0/data/queues.json` — `{"queues":[]}`, not filtered.
- `GET /rq/static/css/main.css` — untouched, no injected link.

---

## Follow-ups

- The theme applies unconditionally. Wrapping the rules in `@media (prefers-color-scheme: dark)` would make it follow the browser, at the cost of a light-mode variant to maintain.
- The `/rq/` endpoint is still unauthenticated — the open finding in `wiki/audits/2026-11-05-security-audit/14-rq-dashboard-auth.md`. The theme does not change that exposure.
- The host's nginx must have `ngx_http_sub_module`; worth confirming on the production host before the first reload.

## References

- Related: [Docker Compose deploy](/pages/2026-08-10-docker-compose-deploy.md)
- Related: [Swarm rolling updates replace the Compose blue/green worker swap](/pages/2026-12-02-swarm-rolling-deploy-replaces-blue-green.md)
- External: <https://github.com/Parallels/rq-dashboard>
