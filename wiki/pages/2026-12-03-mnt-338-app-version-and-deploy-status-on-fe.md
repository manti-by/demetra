---
title: 'MNT-338: App version and deploy status on FE'
generated: {by: demetra, at: '2026-12-04T00:00:00Z'}
description: The session implemented a feature to display the app version and worker deploy status in the browser's bottom-right corner, leveraging data from `pyproject.toml`, Redis, and real-time updates via websockets, with all tests passing successfully.
type: implementation
status: stable
session_id: ses_dc27a36c8ffeHR3PKuYiB5cuHx
services: [AGENTS, Dockerfile, api, app.py, library, daemons/deployer, daemons/swarm, persistence/database, persistence/status_bus, runtime/version, settings, App, App.mobile.test, App.test, ChatPanel.test, ChatPanel, DeployBadge.test, DeployBadge, SessionStateFlow.test, SessionStateFlow, NewChatPage.test, NewChatPage, StyleGuide, test_chats, test_database, test_deploy_status_api, test_deployer, test_dockerfile, test_status_bus, test_swarm, test_version, .sessions, INDEX, 2026-12-03-mnt-331-draft-state-for-chats, 2026-12-03-mnt-338-app-version-and-deploy-status-on-fe]
branch: mnt-338-app-version-and-deploy-status-on-fe
tickets: [MNT-338]
tags: [wiki, feature, backend, frontend]
related: [2026-12-02-swarm-rolling-deploy-replaces-blue-green.md, 2026-12-02-mnt-330-shared-status-broadcaster.md]
---

# MNT-338: App version and deploy status on FE

## TL;DR

This session implemented a feature to display the app version and worker deploy status in the browser's bottom-right corner. The app version is read from `pyproject.toml`, while the deploy status (idle or N updated / M busy) is computed by the deployer daemon and published to Redis. The frontend renders this information using a new `DeployBadge` component that subscribes to a websocket for real-time updates.

## Overview

The implementation introduces two new pieces of information in the browser's bottom-right corner:

1. **App version** — Read from `pyproject.toml` at runtime by a new service (`demetra/services/runtime/version.py`) and exposed via a public REST endpoint.
2. **Deploy status** — Computed by the deployer daemon (the only process with Docker socket access) and published to Redis. The API reads this key and pushes updates to the browser via a websocket.

The deploy status counts the number of worker containers running the target revision ("updated") versus those still on the previous revision ("busy"). The deployer computes these counts and publishes them to Redis, which the API then forwards to the browser.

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

Added functions to encode, decode, publish, and subscribe to deploy status updates:

```python
def publish_deploy_status(*, status: DeployStatus) -> None:
    """Publish the deploy status to Redis."""
```

## Step 4 — Add the Swarm worker helpers

**File:** `demetra/services/daemons/swarm.py`

Added a helper to count the number of worker containers running each revision:

```python
def count_service_revisions(checkout_path: Path, service: str) -> dict[str, int] | None:
    """Count the number of containers running each revision."""
```

## Step 5 — Publish the deploy status from the deployer

**File:** `demetra/services/daemons/deployer.py`

Added a coroutine to compute and publish the deploy status:

```python
async def publish_worker_deploy_status(*, checkout_path: Path, state: DeployState) -> None:
    """Publish the worker rollout progress to Redis."""
```

## Step 6 — Add the REST endpoint

**File:** `demetra/api/deploy.py` (new file)

Added a public REST endpoint to serve the app version and deploy status:

```python
@router.get("/status", response_model=DeployStatusResponse)
async def get_deploy_status() -> DeployStatusResponse:
    """Return the app version and the worker rollout status."""
```

## Step 7 — Add the websocket endpoint

**File:** `demetra/api/watcher.py`

Added a websocket endpoint to push real-time deploy status updates:

```python
@router.websocket("/deploy")
async def watcher_deploy(websocket: WebSocket) -> None:
    """Push deploy status updates over websocket."""
```

## Step 8 — Add the FE component

**File:** `react/src/components/DeployBadge.tsx` (new file)

Added a React component to display the app version and deploy status:

```tsx
export function DeployBadge() {
  const [version, setVersion] = useState<string>("unknown");
  const [deploy, setDeploy] = useState<DeployStatus>({ updated: 0, busy: 0 });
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
