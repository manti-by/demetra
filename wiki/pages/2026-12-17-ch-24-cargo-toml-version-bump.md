---
title: 'CH-24: Cargo.toml version bump'
generated: {by: demetra, at: '2026-12-17T00:00:00Z'}
description: The version bump service was extended to support Rust projects by adding `Cargo.toml` version updates alongside existing `pyproject.toml` handling, reusing section-splicing logic and introducing a manifest/section table while maintaining the existing API and test coverage.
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

This session extended the version bump service to support Rust projects by adding `Cargo.toml` version updates alongside the existing `pyproject.toml` support. The implementation reused existing section-splicing helpers and introduced a manifest/section table to handle both formats. JavaScript support was left out of scope since no `package.json` handling exists in the codebase. All tests passed, and the changes were documented in a new wiki page.

## Overview

The `bump_project_version` service previously only handled `pyproject.toml`'s `[project] version`, leaving Rust projects unaffected. This session added support for `Cargo.toml`'s `[package]` and `[workspace.package]` versions while maintaining the existing API and error-handling behavior. The implementation reused the existing section-splicing helpers (`_find_section_start`, `_find_next_section_start`, and `re.subn`) to avoid duplicating logic.

## Step 1 — Manifest/section table

**File:** `demetra/services/runtime/project.py:330`

A new `MANIFEST_VERSION_SECTIONS` table maps supported manifests to their version-declaring TOML sections:

```python
MANIFEST_VERSION_SECTIONS: tuple[tuple[str, tuple[tuple[str, ...], ...]], ...] = (
    ("pyproject.toml", (("project",),)),
    ("Cargo.toml", (("package",), ("workspace", "package"))),
)
```

`[workspace.package]` was included to handle Rust workspace roots that lack a `[package]` section.

## Step 2 — Axis arithmetic extracted

**File:** `demetra/services/runtime/project.py:378**

The version axis arithmetic (`is_major`, `is_minor`, `is_patch`) was extracted into a standalone `_next_version` function. It preserves components below the bumped axis and keeps any suffix intact. For example, `1.14.1` + `is_major=True` yields `2.14.1`, and `1.2.3-rc.1` + patch yields `1.2.4-rc.1`.

## Step 3 — Per-manifest bump helper

**File:** `demetra/services/runtime/project.py:414`

`_bump_manifest_versions` reads and parses a manifest, walks each section path, and rewrites only the `version = "..."` line using the existing `re.subn`. Non-string versions (e.g., `version.workspace = true`) are logged and skipped. Sections are spliced in descending start order, and the file is written atomically via a temp file.

## Step 4 — `bump_project_version` loops over manifests

**File:** `demetra/services/runtime/project.py:336**

The public function keeps its signature and `str | None` return. It skips non-file manifests, bumps every section it can, logs each bump, and returns the first new version (`pyproject.toml` first) or `None` when nothing was bumped. The docstring was updated to reflect the patch default and Cargo support.

## Test Results

Verified against temporary manifests:
- `Cargo.toml` patch (`0.1.0` → `0.1.1`), minor (`0.2.0`), and major (`1.1.0`) bumps
- Workspace root `[workspace.package]` bumped
- Member crate with `version.workspace = true` returns `None` unchanged
- `[dependencies]` versions untouched
- Directory with both `pyproject.toml` and `Cargo.toml` bumps both and returns the `pyproject.toml` version
- Manifest with both `[package]` and `[workspace.package]` bumps both in one write
- Empty directory, missing version, and invalid version return `None`

`tests/test_project.py::TestBumpCargoVersion` covers these cases, and `TestBumpProjectVersion` is unchanged.

## Follow-ups

- `Cargo.lock` is not refreshed: the local package's version entry stays stale, so CI running `cargo --locked` fails until the lock is regenerated.
- Diverging versions in a mixed Python/Rust repo are bumped independently from their own current value; the build workflow prints the first one bumped.

## References

- External: <Linear ticket URL>
- Related: [2026-09-08-docstring-mcp-search](/pages/2026-09-08-docstring-mcp-search.md)
- Related: [2026-08-21-mnt-176-bump-version-error](/archive/2026-08-21-mnt-176-bump-version-error.md)
