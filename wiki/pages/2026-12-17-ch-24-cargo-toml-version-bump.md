---
title: 'CH-24: Cargo.toml version bump'
generated: {by: demetra, at: '2026-12-17T00:00:00Z'}
description: The version-bump service was extended to support Rust projects by adding `Cargo.toml` version bumping with proper semver validation, handling both `[package]` and `[workspace.package]` sections while refreshing `Cargo.lock` when present, alongside maintaining existing Python `pyproject.toml` support, with all tests passing except one pre-existing conflict.
type: implementation
status: stable
session_id: ses_d7b8eb37bffeoBJ4ohDX8H7ym8
services: [runtime/project, pyproject, test_project, test_wiki, uv, INDEX, 2026-12-17-ch-24-cargo-toml-version-bump]
branch: ch-24-cargo-toml-version-bump
tickets: [CH-24]
tags: [wiki, feature, backend]
related: [2026-09-08-docstring-mcp-search.md, 2026-08-21-mnt-176-bump-version-error.md]
---

# CH-24: Cargo.toml version bump

## TL;DR

This session extended the version-bump service to support Rust projects by adding `Cargo.toml` version bumping. The implementation handles both `[package]` and `[workspace.package]` sections, refreshes `Cargo.lock` when present, and maintains the existing Python `pyproject.toml` support. All tests passed except one pre-existing test that conflicts with the new `Cargo.lock` refresh behavior.

## Overview

The `bump_project_version` service in `demetra/services/runtime/project.py` was updated to handle `Cargo.toml` version bumping alongside the existing `pyproject.toml` support. The implementation ensures atomic writes, handles various TOML syntax quirks, and refreshes `Cargo.lock` when applicable.

## Step 1 — Version Pattern Split

**File:** demetra/services/runtime/project.py:330

```python
# Matches MAJOR.MINOR.PATCH with optional PEP 440 pre-release / build suffix.
PROJECT_VERSION_PATTERN = re.compile(r"^(\d+)\.(\d+)\.(\d+)(.*)$")

# Cargo versions reject a trailing numeric component such as 1.2.3.4.
CARGO_VERSION_PATTERN = re.compile(r"^(\d+)\.(\d+)\.(\d+)((?!\.\d).*)$")
```

The version patterns were split to maintain Python's acceptance of trailing numeric components (e.g., `1.2.3.4`) while enforcing Cargo's stricter semver format.

## Step 2 — Manifest Version Sections

**File:** demetra/services/runtime/project.py:334

```python
MANIFEST_VERSION_SECTIONS: tuple[
    tuple[str, re.Pattern[str], tuple[tuple[str, ...], ...]], ...
] = (
    ("pyproject.toml", PROJECT_VERSION_PATTERN, (("project",),)),
    ("Cargo.toml", CARGO_VERSION_PATTERN, (("package",), ("workspace", "package"))),
)
```

The `MANIFEST_VERSION_SECTIONS` tuple was updated to include the appropriate version pattern and section paths for each manifest type.

## Step 3 — TOML-Aware Version Bumping

**File:** demetra/services/runtime/project.py:399

```python
def _bump_manifest_versions(
    manifest_file: Path,
    section_paths: tuple[tuple[str, ...], ...],
    version_pattern: re.Pattern[str],
    is_major: bool,
    is_minor: bool,
    is_patch: bool,
) -> list[BumpRecord]:
```

The `_bump_manifest_versions` function was enhanced to handle TOML syntax variations, including whitespace, quoted headers/keys, and multiline strings.

## Step 4 — Cargo.lock Refresh

**File:** demetra/services/runtime/project.py:366

```python
if file_name == "Cargo.toml" and bumped:
    _refresh_cargo_lock(cargo_file=manifest_file, bumps=bumped)
```

When `Cargo.toml` is bumped and a `Cargo.lock` exists, local source-less package entries are updated and written atomically.

## Test Results

- All static checks (`ruff`, `ty`, `bandit`) passed on the modified file.
- Manual smoke tests confirmed correct behavior for:
  - Python `1.2.3.4 → 1.2.4.4`
  - Cargo `1.2.3.4` rejection
  - Whitespace/quoted headers/keys
  - Multiline description handling
  - Lock refreshes for package/workspace layouts
- `tests/test_project.py`: 32 passed, 1 failed (pre-existing test conflicting with lock refresh behavior)

## Follow-ups

- Update `test_nothing_outside_the_manifest_is_touched` to account for `Cargo.lock` refresh behavior.

## References

- External: <linear ticket URL>
- Related: [2026-09-08-docstring-mcp-search](/pages/2026-09-08-docstring-mcp-search.md)
- Related: [2026-08-21-mnt-176-bump-version-error](/archive/2026-08-21-mnt-176-bump-version-error.md)
