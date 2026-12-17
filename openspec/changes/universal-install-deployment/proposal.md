# Universal install and deployment lifecycle

Make MCP Lab installable, operable and removable from a clean clone with one
command, on any Docker host, without author-machine prerequisites.

## Why

The product ran in production through an opt-in deployment host Compose override and
manual host preparation. A new user could not go from `git clone` to a
working Core + Broker without machine-specific knowledge. The generic
`compose.yaml` referenced a Broker socket but defined no Broker service, and
the CLI had no lifecycle commands.

## What changes

- `./mcp-lab` root wrapper materialises the pinned uv runtime and delegates
  to the CLI.
- `mcp_lab.deploy` implements `install/start/stop/restart/update/logs/
  uninstall` over fixed-argv `docker compose` invocations.
- `compose.yaml` gains a generic `broker` service (same immutable image,
  state-root bind at an identical host/container path, Docker socket group,
  staging GID) so one Compose project runs Core + Broker anywhere.
- `MCP_LAB_STATE_GID` lets the Broker join the state root's group, so
  installation works with or without root.
- `.env.example` documents every deployment variable.

## Capabilities

### Modified capabilities

- `platform`: one-command clean-host installation, generic Core+Broker
  Compose deployment and a unified lifecycle CLI.