# Verification — universal install and deployment lifecycle

Date: 2026-12-12. Host: Linux x86_64, Docker Engine 29.10.1, no passwordless
sudo (fallback path exercised).

## Clean-clone installation

`git clone` of `main` at `b3c1ced9` into a fresh directory, `.env` pre-seeded
with a scratch state root and a dedicated image tag, then `./mcp-lab install`:

- exit code 0; result JSON `status: installed`, `state_gid: 1000` (no-root
  fallback), all four developer components reported by the in-container
  smoke test.
- Broker healthy, Core `core_status: ready`, `state_status: ready`.

## Lifecycle

- `./mcp-lab status` → core ready, state ready.
- `./mcp-lab doctor` → exit 0.
- `./mcp-lab logs --service broker` → broker log line.
- `./mcp-lab stop` → both services exited; `start` and `restart` → exit 0.
- `./mcp-lab uninstall` → containers removed, state root survives.
- `./mcp-lab uninstall --purge` → refuses without `--confirm`.
- `./mcp-lab uninstall --purge --confirm` → clear actionable error when the
  state root contains container-owned parts and sudo is unavailable.

## Tests

Full suite: 771 passed, 2 skipped, 0 failed (385 s). The 12 prior environment
errors are gone (hermetic state). The 2 skips are pre-existing platform
limitations: `test_integration_beads` (pinned `bd` not on PATH) and
`test_infrastructure_linux` (systemctl behind non-interactive sudo).

`tests/test_deploy.py`: 13 passed.

## Compose

`docker compose config --quiet` passes for the generic layout and for
`compose.yaml:deploy/compose.minipc.yaml`; the override keeps project name
`mcp-lab-live` and its own Broker command/volumes/identity.

## Clean-VM end-to-end (published GitHub only)

Date: 2026-12-12. A clean QEMU/KVM VM (Ubuntu 24.04 noble cloud image, 2.4 GiB
root fs + a 30 GiB `vdb` used as the Docker data-root) installed **solely from
the published GitHub `main`** (`git clone https://github.com/Joka-kun/mcp-lab.git`
then `./mcp-lab install`). The tiny root fs required relocating the uv cache,
containerd state and the runtime state root onto `vdb`; the install itself is
unchanged.

Full developer cycle, all state operations inside the Core container (the state
root is container-owned 2710, so the host CLI cannot touch it directly):

- `./mcp-lab install` → exit 0; Broker healthy, Core ready, four components.
- `workspace add` / `project attach` / `grant-git-publish-acl.sh` → ok.
- Beads task created (`bd init` + `bd create`), store shared with the container
  user via chgrp/chmod/setfacl.
- Single MCP session (`dev_claim` → `dev_submit_patch` → worker → review →
  `dev_publish_local`): review **approved**, local branch
  `mcp-lab/run-<run>-attempt-<attempt>` published (commit + tree recorded).
- `workflow complete-task` → Beads task **closed**.
- `backup create` / `backup verify` → `backup_ok`; stop, move registry aside,
  `backup restore`, start → `restore_ok`.
- `scripts/compose-update.sh --confirm` → updated; `mcp-lab:rollback` image
  retained and a state snapshot `upgrade-backup-<stamp>` created.
- Harness exit code 0 (`E2E_DONE`).

## ARM64 (verified separately)

On the x86_64 host under `qemu-aarch64` with an aarch64 sysroot: the pinned
beads/openspec/codebase-memory artifacts match their SHA-256 and size and
execute (bd 1.3.4, openspec 2.3.0, CBM 0.12.1). Windows/macOS are **not**
declared supported until real tests exist.

## Post-release fixes surfaced by the VM run

- `0be005ca` fix(deploy): create the projects catalog through sudo when the
  state root is not user-writable (+ regression test).
- `60201225` fix(orchestrator): force run directories back to owner-only
  mode 0700 (a setgid state root propagated the setgid bit) (+ test).
- `bd3ab359` / `26c7a5a1` / `2bb92594` feat(compose): optional
  `MCP_LAB_GIT_SAFE_*` passthrough, expose `MCP_LAB_PROJECTS_ROOT` to Core and
  share `MCP_LAB_STATE_DIR` with the Broker so workspace resolution and Git
  ownership exceptions work inside the containers.

Full suite after these fixes: 775 tests, 0 failed, 2 skipped.