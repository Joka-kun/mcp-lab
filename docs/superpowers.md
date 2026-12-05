# Superpowers — agent-side Developer component

Superpowers is the agent-side skills and engineering-methodology component of the Developer profile. It is not an MCP server, background daemon, task store or second workflow engine. Beads owns task state; OpenSpec owns specification artifacts; Codebase Memory owns the code graph. Superpowers contributes the agent's engineering skills.

## Pinned source

MCP Lab pins Superpowers **7.0.2** to Git commit `22f0b463e7a5e579904dd6211a520321035526f7` in `versions/components.lock.json`. The repository-scoped Codex marketplace entry in `.agents/plugins/marketplace.json` points directly to that commit, not to a moving branch or `latest` tag.

The plugin is opt-in:

- `installation: AVAILABLE` makes it discoverable without installing it automatically.
- Authentication is requested on installation.
- MCP Lab does not copy or vendor the upstream skill files.
- MCP Lab does not edit user-level Codex configuration or silently install/enable the plugin.
- CI fetches the exact commit and verifies the upstream `.codex-plugin/plugin.json`, MIT license and required skill manifests.

## Codex CLI

From the MCP Lab repository root, explicitly add the repository marketplace:

~~~sh
codex plugin marketplace add .
codex plugin marketplace list
~~~

Then open Codex and run `/plugins`. Select the **MCP Lab Developer** marketplace, choose **Superpowers**, and install it. Start a new session after installation so the harness loads the plugin's skills.

The marketplace registration and plugin installation are user-initiated Codex actions. MCP Lab only supplies the pinned repository entry and does not run these commands on the operator's behalf.

## Codex App

The Codex/ChatGPT desktop app can discover a repository marketplace at `.agents/plugins/marketplace.json` when the repository is trusted.

1. Open the MCP Lab repository as a trusted project.
2. Restart the desktop app after adding or changing the marketplace file.
3. Open the Plugins Directory and select **MCP Lab Developer**.
4. Install **Superpowers** and start a new session.

Do not add an `.codex/config.toml` auto-enable rule. Discovery and installation remain explicit operator choices.

## Verify the installation

- `codex plugin marketplace list` shows the `mcp-lab-developer` marketplace.
- The Plugins Directory shows Superpowers with version **7.0.2**.
- A new agent session can discover the `using-superpowers` bootstrap skill and the required engineering skills, including brainstorming, test-driven-development, systematic-debugging, verification-before-completion, using-git-worktrees and subagent-driven-development.

A passing repository CI check verifies the pinned upstream package and marketplace metadata; it does **not** prove that a particular user's Codex App/CLI has installed or loaded the plugin. Real harness installation and skill-discovery acceptance remain open until exercised in a clean agent profile.

## Other agent harnesses

Superpowers supports several other harnesses, but their installation flows differ. Follow the pinned upstream README and the harness's native plugin/extension mechanism. MCP Lab does not run arbitrary install commands or modify other agent homes automatically. A harness is not considered qualified until its own installation and skill-discovery flow has been tested.

Upstream: [obra/superpowers](https://github.com/obra/superpowers) · [installation instructions](https://github.com/obra/superpowers/blob/22f0b463e7a5e579904dd6211a520321035526f7/README.md)
