# ADR 0019 — Reproducible Python dependency lock

**Status:** Accepted
**Date:** 2026-12-05

## Context

MCP Lab pins its direct MCP SDK dependency and build backend in `pyproject.toml`, but a plain pip installation resolves transitive runtime packages at install time. CI could therefore test different dependency graphs on different days, even when the source commit is unchanged. The wheel smoke test also resolved runtime dependencies independently from the main test environment.

MCP Lab already has a separate checksum-and-size manifest for external component binaries. Python package resolution must be reproducible without turning uv into another runtime service or component manager.

## Decision

- Keep direct runtime and build requirements in `pyproject.toml`.
- Commit `uv.lock` with exact transitive package versions and registry artifact hashes.
- Pin the lockfile toolchain to a single uv release through `tool.uv.required-version` and the CI setup step (0.10.0 initially; raised to 0.13.13 on 2026-12-07 for the fixed advisories GHSA-4gg8-gxpx-9rph, GHSA-pjjw-68hj-v9mw and GHSA-hq85-5cpj-mr62, with the committed `uv.lock` verified unchanged).
- Use `uv sync --locked --no-dev` and `uv run --locked` for source-checkout development and CI. A stale lock is a hard failure.
- Build the isolated wheel with uv, export the locked runtime dependencies with hashes, then install the wheel and its runtime graph with `uv pip` without dependency re-resolution.
- Keep plain `pip install .` supported for direct installs, while documenting that pip does not enforce `uv.lock`.
- Keep external Beads, OpenSpec, Codebase Memory and Superpowers artifacts under `versions/components.lock.json`; they are not Python dependencies.

## Consequences

- CI and reproducible development use one resolved Python runtime graph.
- Updating the MCP SDK or a transitive package requires a deliberate lock update and a full test run.
- uv is a developer/CI tool only; it is not installed as a runtime daemon or exposed as an MCP service.
- Direct pip installations remain convenient but are not claimed to be lock-reproducible.
