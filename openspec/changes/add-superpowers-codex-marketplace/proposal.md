# Proposal: Pinned Superpowers agent-plugin discovery

## Why

Superpowers is a mandatory Developer Ecosystem component, but it is agent-side rather than a daemon or MCP server. The component lock already pins version 7.0.2 to an exact upstream Git commit, while the repository does not yet expose a native, discoverable installation path for Codex.

MCP Lab should integrate through the agent harness's supported plugin marketplace rather than copying skill files, inventing a plugin loader or editing user-level configuration.

## What Changes

- Add a repo-scoped Codex marketplace entry for Superpowers, pinned to the exact upstream commit.
- Keep installation opt-in and require the operator to install it through Codex's native plugin UI/CLI.
- Verify the pinned upstream plugin manifest, version, license and required skill files in CI.
- Document Codex App/CLI installation and distinguish metadata verification from real harness acceptance.

## Capabilities

### New Capabilities

- pinned-agent-plugin-discovery: make the exact pinned Superpowers plugin discoverable to Codex without automatic installation.

### Modified Capabilities

- native-developer-ecosystem: clarify the agent-side plugin boundary and explicit installation consent.

## Impact

- Adds one small `.agents/plugins/marketplace.json` file and a validator/test suite.
- Adds no runtime dependency, MCP tool, daemon, vendored skill tree or user-home mutation.
- Real Codex installation and skill-discovery verification remain an independent acceptance gate.
