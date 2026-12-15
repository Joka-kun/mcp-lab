# MCP Lab — Installation Guide

## Supported platforms

| Platform | Architecture | Status |
|---|---|---|
| Linux | x86_64 | Qualified (production deployment, full test suite) |
| Linux | aarch64 | Component artifacts qualified (SHA-256 + execution under qemu); Docker Engine required natively |
| Windows | x86_64 / ARM64 | Supported through WSL2 + Docker Desktop; not separately qualified |
| macOS | Apple Silicon | Supported through Docker Desktop; not separately qualified |
| macOS | Intel | Not supported: pinned component artifacts are Linux-only |

The image is multi-arch (amd64/arm64) and digest-pinned. Do not treat a
platform as supported until you have run `./mcp-lab install` and
`./mcp-lab status` on it.

Set `MCP_LAB_REPOSITORY_URL` to the URL of the repository or fork you trust.

## One-command installation

```bash
git clone "$MCP_LAB_REPOSITORY_URL" mcp-lab
cd mcp-lab
./mcp-lab install
```

The wrapper materialises `.venv` from `uv.lock` on first use (requires `uv`;
no global Python packages). `install` then performs, in order:

1. Platform and architecture check (warns, does not fail, on unqualified hosts).
2. Docker Engine, daemon and Compose plugin checks with actionable errors.
3. `.env` creation from `.env.example` and upsert of detected values
   (Docker socket path, socket GID, checkout Git SHA).
4. State root creation (`MCP_LAB_STATE_ROOT`, default `/var/lib/mcp-lab/.state`):
   with root it takes the container identity `65532:65532` mode `2710`; without
   root it keeps your group, mode `2770`, and the Broker joins that GID.
5. Image build (`docker compose build mcp`): pinned base image, pinned
   Beads/OpenSpec/Codebase Memory release archives (SHA-256 + size verified),
   pinned Docker CLI, independent reviewer script.
6. `docker compose up -d` — Core (`mcp`) and Broker sidecar from the same image.
7. Readiness wait: Broker healthcheck, then `mcp-lab status` inside Core.
8. Smoke test: `mcp-lab components list` must report all four developer components.
9. Prints the MCP client connection instructions.

There are no migrations, no global services, no manual ACLs and no Docker
networks to create. Everything lives in the checkout plus `MCP_LAB_STATE_ROOT`.

## Lifecycle commands

```bash
./mcp-lab install [--skip-build]   # install or repair (idempotent)
./mcp-lab start                    # up + wait for readiness
./mcp-lab stop                     # stop services
./mcp-lab restart                  # restart + wait for readiness
./mcp-lab status                   # Core/component status JSON
./mcp-lab doctor                   # host/state/Docker indicators
./mcp-lab update [--include-broker]  # confirmed update with rollback
./mcp-lab backup create|verify|restore <path>
./mcp-lab logs [--service mcp|broker] [--tail N] [-f]
./mcp-lab uninstall [--purge --confirm]
```

Exit codes: `0` success, `1` deployment/runtime error (message is actionable),
`2` usage error.

## Source installation (without Docker)

For CLI-only use (local workspaces, components, workflow):

```bash
./mcp-lab bootstrap --profile developer
./mcp-lab components list
./mcp-lab server run
```

The wrapper materialises the pinned runtime in a per-install machine-local
directory (`${XDG_DATA_HOME:-~/.local/share}/mcp-lab/venv/<checkout>-<hash>`,
override with `MCP_LAB_VENV`) and recreates it whenever its integrity probe
fails, so independent installations on one host and the same checkout on
several hosts never share one environment.

### Shared or NFS-mounted checkout

When one checkout is mounted on several hosts at different absolute paths (for
example an NFS export used by a development host and a production deployment host), never
share one `.venv` between them: absolute-path shebangs and the interpreter
symlink are host-specific. The machine-local runtime above removes that
coupling. If a workspace is registered at a path that exists on only one host,
make it resolve on every host with a bind mount rather than a symlink (the
registry rejects symlinked roots):

```bash
sudo mount --bind <checkout-path-on-this-host> <project-root>
echo '<checkout-path-on-this-host> <project-root> none bind 0 0' | sudo tee -a /etc/fstab
```

## Offline / air-gapped hosts

Build once on a connected host, then transfer:

```bash
docker compose build
docker save mcp-lab:local | gzip > mcp-lab.tar.gz
# on the target:
gunzip -c mcp-lab.tar.gz | docker load
./mcp-lab install --skip-build
```

## Uninstall

```bash
./mcp-lab uninstall            # removes containers; state root survives
./mcp-lab uninstall --purge --confirm   # also removes the state root
```

User data (state root, backups) is never touched by updates or restarts.