# Design: Pinned Superpowers agent-plugin discovery

## Context

The Developer Ecosystem pins Superpowers 7.0.2 at commit `22f0b463e7a5e579904dd6211a520321035526f7`. The upstream repository includes a Codex-compatible `.codex-plugin/plugin.json` manifest and native `skills/` directory. OpenAI's plugin documentation supports repo-scoped marketplaces under `.agents/plugins/marketplace.json` and Git-backed plugin sources pinned by `sha`.

## Goals

- Expose one exact Superpowers commit through Codex's native marketplace.
- Keep the plugin discoverable but not auto-installed.
- Verify upstream package identity and required skills in CI.
- Keep upstream skill files and user agent state outside the MCP Lab repository.

## Non-goals

- Reimplement Superpowers skills or install a second skill engine.
- Run Superpowers as a daemon/MCP server.
- Automatically edit `~/.codex`, install or enable the plugin, or alter other agent harnesses.
- Claim real harness acceptance from static manifest checks.

## Technical approach

- Add `.agents/plugins/marketplace.json` with `source: url`, the official repository URL and exact `sha`.
- Set marketplace policy to `AVAILABLE` and `ON_INSTALL`.
- Add a standard-library validator for the marketplace entry and upstream plugin manifest.
- In CI, fetch the exact commit, verify `.codex-plugin/plugin.json`, version 7.0.2, MIT license and the required skill frontmatter.
- Keep the local installation steps in a dedicated guide. Codex CLI can register the marketplace explicitly; the desktop app can discover the repository marketplace in a trusted project.
- Leave the component qualification partial until a clean Codex App/CLI profile confirms plugin installation and skill discovery.

## Security and consent

The marketplace does not install or enable the plugin by itself. Do not add a repo config that auto-enables it. User-level Codex marketplace registration and plugin installation require explicit operator action. The validator reads the checked-out upstream source but never executes its scripts.

## Trade-offs

- A Git SHA pin is more precise than a release tag and avoids silently tracking upstream changes.
- A repo-scoped marketplace avoids vendoring a large skills tree and preserves upstream ownership.
- Static CI checks can prove the selected package is present and structurally valid, but cannot prove a real agent harness loaded it.
