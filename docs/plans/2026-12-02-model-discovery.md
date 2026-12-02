# HY3D Model Discovery Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Refresh the public HY3D international catalog and expose safe read-only account activation discovery.

**Architecture:** Keep legacy Global Pro generation unchanged. A separate discovery module runs only authenticated thcli model/endpoint list commands for the international site, handles pagination, filters the hy-3d- prefix and reports catalog status separately from account activation. An account-neutral package snapshot provides offline catalog results.

**Tech Stack:** Existing Python package, optional separately installed/authenticated thcli, pytest, official TokenHub metadata and documentation.

## Scope decisions

- Prefer live discovery over a hard-coded model allowlist; a full Vision scan finds entries absent from the public documentation table.
- Do not claim catalog online means activated or successfully inferred. Read-only checks establish activation, enabled postpaid, and currently unexpired free quota only.
- Do not port generation in a catalog-refresh task. TokenHub model IDs must never be forwarded as legacy Global Pro Model values.
- Public files contain platform metadata only, never the current account endpoints, quota, identities or keys.
- Use existing international thcli credentials without copying them into the repository. No login, activation, free-quota claims, API-key creation, or paid generation.

## Task 1: Discovery tests and implementation

**Files:** `tests/test_discovery.py`, `src/hy3d_intl/discovery.py`, `src/hy3d_intl/model_catalog.json`.

1. Write failing tests for dynamic prefix filtering, international-site region filtering, model/endpoint pagination, fail-closed errors, safe account projections, and active vs virtual endpoints.
2. Run `uv run pytest --basetemp=.pytest_cache/tmp tests/test_discovery.py -q`; confirm missing-feature failures.
3. Implement offline snapshot and live discovery, only allowing `models list` and `endpoint list` with explicit intl site and region. Parse all pages, preserve truthful unknowns, reject malformed responses and incomplete pagination.
4. Fetch the current platform catalog and write an explicit public-field projection as the packaged snapshot.

## Task 2: English interfaces and current README

**Files:** `src/hy3d_intl/core.py`, `src/hy3d_intl/cli.py`, `src/hy3d_intl/server.py`, `tests/test_interfaces.py`, `tests/test_protocol.py`, `README.md`.

1. Write failing tests for `models`, `models --live --check-access`, and a read-only `hy3d_list_models` MCP tool. Update protocol inventory from six to seven tools.
2. Expose offline/live discovery and account checks without changing generation semantics. Run live CLI discovery using the original local credentials.
3. Replace the old model-only table with one master table of current TokenHub IDs and legacy API values, regions, status and adapter support. Keep personal readiness results in the chat, not GitHub.

## Task 3: Verify and publish

1. Run full tests, lint, format and package build. Verify the wheel contains the snapshot.
2. Review diff and tracked files for private account data and secrets.
3. Commit and push the existing public origin, then verify remote main matches local. No new ZIP or redundant report.
