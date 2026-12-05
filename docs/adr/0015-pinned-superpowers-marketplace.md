# ADR 0015: Expose pinned Superpowers through a repo-scoped Codex marketplace

- **Status:** Accepted
- **Date:** 2026-12-05

## Context

Superpowers is an agent-side skills package, not a daemon or MCP service. Its installation mechanism is harness-specific. The upstream v7.0.2 release includes a Codex-compatible plugin manifest and skills directory. Codex supports repository-scoped marketplaces and Git-backed plugin sources pinned to an exact commit.

MCP Lab needs to make the selected version discoverable without copying upstream skills into this repository, silently editing user-level agent configuration, or installing/enabling a plugin without operator consent.

## Decision

1. Pin Superpowers 7.0.2 to commit `22f0b463e7a5e579904dd6211a520321035526f7` in the component lock.
2. Publish one repo-scoped marketplace entry at `.agents/plugins/marketplace.json`.
3. Use a GitHub-root plugin source with an exact `sha` selector; never use a moving branch or `latest`.
4. Set installation policy to `AVAILABLE`, not `INSTALLED_BY_DEFAULT`. Installation and enablement are explicit operator actions in the supported Codex UI/CLI.
5. Do not vendor the skill tree, run Superpowers as a service, or modify user-level agent configuration from MCP Lab.
6. Verify the pinned upstream plugin manifest, version, license and required skill files in CI. Treat this as package-integrity/discovery metadata verification, not proof of installation in a real user harness.
7. Qualify other harnesses separately through their native documented plugin mechanisms.

## Consequences

- Codex can discover the exact pinned Superpowers release from a trusted MCP Lab repository.
- The MCP Lab repository contains only a small marketplace manifest and no copied upstream skill files.
- User-level plugin installation remains explicit and reversible through Codex's native plugin controls.
- Real Codex App/CLI installation, skill discovery and workflow exercise remain release gates.
