---
title: 'MNT-338: App version and deploy status on FE'
generated: {by: demetra, at: '2026-12-03T00:00:00Z'}
description: This session implemented a feature to display the app version and worker deploy status in the browser's bottom-right corner by reading the version from pyproject.toml, computing the deploy status via the deployer daemon, and rendering it with a new DeployBadge component that subscribes to real-time updates via websocket.
type: implementation
status: stable
session_id: ses_dc27a36c8ffeHR3PKuYiB5cuHx
services: [AGENTS, api, app.py, library, daemons/deployer, daemons/swarm, persistence/status_bus, runtime/version, settings, pyproject, App, App.mobile.test, App.test, DeployBadge.test, DeployBadge, test_deploy_status_api, test_deployer, test_status_bus, test_swarm, test_version, uv, .sessions, INDEX, 2026-12-03-mnt-338-app-version-and-deploy-status-on-fe]
branch: mnt-338-app-version-and-deploy-status-on-fe
tickets: [MNT-338]
tags: [wiki, feature, backend, frontend]
related: [2026-12-02-swarm-rolling-deploy-replaces-blue-green.md, 2026-12-02-mnt-330-shared-status-broadcaster.md]
---

# MNT-338: App version and deploy status on FE

## TL;DR

This session implemented a feature to display the app version and worker deploy status in the browser's bottom-right corner. The app version is read from `pyproject.toml`, while the deploy status (idle or N updated / M busy) is computed by the deployer daemon and published to Redis. The frontend renders this information using a new `DeployBadge` component that subscribes to a websocket for real-time updates.

## Overview

The implementation introduces two new pieces of information to the UI:
- **App version** — Read from `pyproject.toml` at runtime by a new service (`demetra/services/runtime/version.py`) and exposed via a public REST endpoint.
- **Deploy status** — Computed by the deployer daemon, which counts worker replicas by image revision label and publishes the counts to Redis. The API reads this data and pushes it to the browser via a websocket.

## Step 1 — Add the data models

**File:** `demetra/library/models.py`

Added two dataclasses to represent the deploy status and app info:

```python
@dataclass
class DeployStatus:
    updated: int = 0
    busy: int = 0
    total: int = 0
    target_revision: str | None = None
    state: str | None = None

@dataclass
class AppInfo:
    version: str
    deploy: DeployStatus
```

## Step 2 — Add the version reader

**File:** `demetra/services/runtime/version.py` (new file)

Added a service to read the app version from `pyproject.toml`:

```python
def read_app_version(paths: Sequence[Path] | None = None) -> str:
    """Return the version declared in pyproject.toml, or "unknown"."""
```

## Step 3 — Extend the status bus

**File:** `demetra/services/persistence/status_bus.py`

Added helpers to encode/decode and publish/subscribe deploy statuses:

```python
async def publish_deploy_status(*, status: DeployStatus) -> None:
    """Publish a deploy status to the Redis channel."""
```

## Step 4 — Add the Swarm worker helpers

**File:** `demetra/services/daemons/swarm.py`

Added a helper to count worker revisions:

```python
def count_service_revisions(checkout_path: Path, service: str) -> dict[str, int] | None:
    """Count the worker containers still on the previous revision."""
```

## Step 5 — Publish the deploy status from the deployer

**File:** `demetra/services/daemons/deployer.py`

Added a coroutine to compute and publish the deploy status:

```python
async def publish_worker_deploy_status(*, checkout_path: Path, state: DeployState) -> None:
    """Publish the worker rollout status to Redis."""
```

## Step 6 — Add the REST endpoint

**File:** `demetra/api/deploy.py` (new file)

Added a public endpoint to serve the app version and deploy status:

```python
@router.get("/status", response_model=AppInfo)
async def get_deploy_status_endpoint() -> AppInfo:
    """Return the app version and the current worker rollout status."""
```

## Step 7 — Add the websocket endpoint

**File:** `demetra/api/watcher.py`

Added a websocket endpoint to stream deploy status updates:

```python
@router.websocket("/deploy")
async def watcher_deploy(websocket: WebSocket) -> None:
    """Stream the worker rollout status over WebSocket in real-time."""
```

## Step 8 — Add the FE API helper

**File:** `react/src/services/api.ts`

Added TypeScript types and a fetch helper for the deploy status:

```ts
export async function getDeployStatus(): Promise<AppInfo | null> {
    return authenticatedFetch("/api/v1/deploy/status");
}
```

## Step 9 — Add the badge component

**File:** `react/src/components/DeployBadge.tsx` (new file)

Added a fixed-position badge component that renders the version and deploy status:

```tsx
export function DeployBadge() {
    const [status, setStatus] = useState<DeployStatus | null>(null);
    // ...
}
```

## Step 10 — Style the badge

**File:** `react/src/App.css`

Added styles for the badge:

```css
.deploy-badge {
    position: fixed;
    bottom: 1rem;
    right: 1rem;
    z-index: 10;
}
```

## Step 11 — Mount the badge

**File:** `react/src/App.tsx`

Mounted the badge outside the user conditional so it renders on the login screen:

```tsx
function App() {
    return (
        <div className="app">
            <DeployBadge />
            {/* ... */}
        </div>
    );
}
```

## Test Results

All tests passed:
- Backend: `tests/test_version.py`, `tests/test_deploy_status_api.py`, `tests/test_deployer.py`, `tests/test_status_bus.py`
- Frontend: `react/src/components/DeployBadge.test.tsx`

## Follow-ups

- None

## References
- External: https://linear.app/mnt/issue/MNT-338/app-version-and-deploy-status-on-fe
- Related: [2026-12-02-swarm-rolling-deploy-replaces-blue-green](/pages/2026-12-02-swarm-rolling-deploy-replaces-blue-green.md)
- Related: [2026-12-02-mnt-330-shared-status-broadcaster](/pages/2026-12-02-mnt-330-shared-status-broadcaster.md)
