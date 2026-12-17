# Design — universal install and deployment lifecycle

## State root identity

Worker bind sources are resolved by the Docker daemon on the host, so Core,
Broker and every Worker must see the state root at one identical absolute
path. The generic deployment therefore bind-mounts `MCP_LAB_STATE_ROOT` at
the same path in both services instead of using a named volume.

The Broker validates that `execution_root` is group-traversable and owned by
its staging GID. Two identities are supported:

- with root: `65532:65532`, mode `2710`, `MCP_LAB_STATE_GID=65532`;
- without root: the invoking user's existing group, mode `2770`, and the
  Broker joins that GID through `group_add` + `--staging-gid`.

A password-required `sudo` is treated as unavailable (`sudo -n true` probe),
so the fallback path is taken automatically.

## Compose merge

`deploy/compose.minipc.yaml` remains the opt-in machine override. Its
`broker` service replaces the generic command/volumes/user/group_add, and its
`name: mcp-lab-live` replaces the generic project name, so the production
stack is unchanged by the generic additions.

## CLI shape

Lifecycle commands live in `mcp_lab.deploy` and are dispatched from `cli.py`
with the existing error mapping (`DeployError` → exit 1). `update` delegates
to the qualified `scripts/compose-update.sh --confirm` (rehearsal + rollback).
`uninstall --purge` requires `--confirm`. All host interaction is fixed argv;
no shell strings.

## Wrapper

`./mcp-lab` is POSIX sh: it cds to the checkout, creates `.venv` from
`uv.lock` once (requires `uv`), then execs `.venv/bin/mcp-lab`. No global
packages, nothing outside the checkout.