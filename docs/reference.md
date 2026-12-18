# MCP Lab reference

[Update from a private MCP session using GitHub main or committed local HEAD](self-update.md).


MCP Lab is a standalone self-hosted AI developer and infrastructure platform. It replaces the previous Home Lab control plane rather than extending it, while keeping domain logic and data ownership in mature upstream projects.

## Quick Start

Set `MCP_LAB_REPOSITORY_URL` to a trusted repository or fork URL.

```bash
git clone "$MCP_LAB_REPOSITORY_URL" mcp-lab
cd mcp-lab
./mcp-lab install
```

One command checks Docker, writes `.env`, prepares the state root, builds the
pinned image (components SHA-256 verified), starts Core + Broker, waits for
readiness and runs a component smoke test. Connect any MCP client with
`docker compose exec -T mcp mcp-lab server run`.

Documentation: [Quick Start](../QUICKSTART.md) · [Installation](../INSTALL.md) ·
[Configuration](../CONFIGURATION.md) · [Upgrade](../UPGRADE.md) ·
[Backup and Restore](../BACKUP_RESTORE.md) · [Troubleshooting](../TROUBLESHOOTING.md) ·
[Security](../SECURITY.md) · [Changelog](../CHANGELOG.md)

## Connecting an agent

Select a workspace with `workspace_list`, then call `dev_workspace_context` with its full ID.
Check `unfinished` before starting new work. [Resume work across chats](agent-navigation.md#resume-work-across-chats) with the same Beads task, a fresh session and a private checkpoint.
The response gives the current revision, entry points, ready tasks, active requirements,
index status and the tools relevant to your access profile. Follow the
[agent navigation guide](agent-navigation.md) for native task links, code dependencies and delivery.

## Product domains

- **Developer Ecosystem:** Beads, OpenSpec, Codebase Memory and Superpowers.
- **Infrastructure:** scoped Linux, SSH, Docker, network, files and compute capabilities, introduced behind explicit security boundaries.

MCP Lab integrates and manages these tools. It does not create a second task database, specification engine, code graph or agent methodology.

**No installed Home Lab is a product dependency or source of truth.** MCP Lab owns its installer, CLI, runtime, local configuration/state, workspace registry, component lifecycle, access policy, health, audit, backup and recovery. No Home Lab registry, AI-dev service, API, connector or daemon is contacted. Any future migration/import from an existing system is separate, optional and explicitly requested.

## Current implementation

MCP Lab includes:

- One canonical MCP server using the official MCP Python SDK 2.3.0.
- An installed mcp-lab CLI for status, bounded host/network diagnostics, SSH-context Docker inventory, component management and STDIO server startup.
- A managed Codebase Memory index/receipt workflow bound to an explicit clean Git workspace, exact revision, installed binary identity and requested coverage paths.
- A project-local artifact installer that verifies pinned release SHA-256 and byte size, rejects untrusted redirects and unsafe archive members, and copies only an allowlisted executable from the archive.
- A wheel that includes the canonical component manifest and can run without a source checkout.
- An MCP Lab-owned workspace registry backed by embedded SQLite in the user's state directory.
- Explicit workspace add on the CLI and catalog attachment in MCP, with workspace listing in both, plus read-only unregister preview and guarded metadata-only removal. Registration stores only a canonical path and metadata; it never scans the host or reads project files. Removal requires the exact ID and current name and refuses live dependencies; workspace files and execution history are preserved.
- A bounded native OpenSpec CLI for list/show/strict validation and confirmed archive, scoped to registered workspace IDs and reusing the shared process runner.

Interface v16 serves one stable tool catalog across full, read-only and project-management connections. Permission ceilings are enforced when a tool is called, not by hiding tools from the client. Read-only connections retain bounded workspace Git status and other non-content reads, but source-file reads and all mutations are denied. Project-management connections retain those metadata reads and may attach only catalog-approved projects; source-file reads and all other writes are denied. The catalog includes status/inventory, project discovery and attachment, Beads task search/context/results/queue and authoring, bounded workspace Git/file access, OpenSpec authoring and validation, pinned Superpowers skill reads, Codebase Memory status/indexing, isolated verification, explicit stale candidate replay, independent review, exact-tree GitHub export/receipt, confirmed local Git branch publication, and typed infrastructure operations. Project registration remains CLI-controlled; MCP attachment is limited to explicitly selected projects discovered inside the configured catalog. Docker inventory requires `MCP_LAB_DOCKER_CONTEXT` naming a Docker context with an SSH endpoint. Without it, inventory is unavailable; MCP Lab never falls back to the local socket. The infrastructure tools provide internal target metadata, per-target operation grants, a typed Docker operation catalog and durable action preparation and confirmation. The canonical tool catalog is pinned by `tests/test_server.py`. The roadmap and OpenSpec track MCP Lab development.

The [development workflow](architecture.md#12-development-workflow) can verify and independently review a local patch without a GitHub account, then publish it either as a local Git branch or, with a GitHub binding, as a draft PR. See the [roadmap](../ROADMAP.md) for what remains.

See [cross-chat integration and confirmed delivery](mcp-workflow.md#coordinating-work-from-multiple-chats) for candidate selection, independent review, main synchronization and guarded rollout.

### Optional Linux terminals

[Enroll Linux accounts](host-terminal.md) on the deployment host or on LAN devices. After the [one-time setup](host-terminal.md), ask the agent to add a machine by name and an existing SSH destination, for example `host_add(target="Desk", ssh="operator@desk")`. The host checks the login before saving it. Remove that name with `host_remove(target="Desk", confirmed=true)` after confirmation. A trusted full connection can inspect a device with `host_targets`, run installed programs as that user through `host_terminal`, and request harness consent for one exact `host_sudo` invocation. Every full client receives the account's file and application access. The default installation exposes no devices. A missing target never falls back to Core.

Select site-specific Compose overlays explicitly through `COMPOSE_FILE` in the deployment environment or `.env`. Use absolute file paths when launching a client or tunnel from outside the checkout. Preserve the same list for updates and recovery.

### Execution and verification

Compose runs Core and the Host Execution Broker as separate services from the same image. Core sends Worker requests over a Unix socket. Broker checks the image, resource budget and checkout provenance. If Broker is unavailable, the request fails. The optional [host Broker service](../deploy/mcp-lab-broker.service) remains a compatibility template. Only explicit local development uses `MCP_LAB_EXECUTION_MODE=direct`. See [execution boundaries](execution-broker.md).

`lab_status` combines installation metadata with the current integrity aggregate. Check `component_integrity_status` and the per-component results from `developer_components` before relying on a component. Qualification is tracked separately. A candidate download alone does not qualify a component.

Use `codebase_status` to check the registered workspace's revision, clean tree, index identity and coverage. Full profiles can call `codebase_index` for an explicit clean HEAD. Pass `reuse_fresh=true` to reuse an exact-revision receipt after verifying the installed binary, requested mode and native coverage. Otherwise, MCP Lab runs indexing in the requested mode (`fast` by default), even if a matching receipt already exists. Scout search and trace require verified coverage. Trace is for navigation. Resolve source citations through search.

The CLI also provides bounded OpenSpec list/show/strict-validate/archive operations. Every operation requires a registered workspace ID; archive additionally requires `--confirm`. OpenSpec remains the specification engine, while MCP Lab reuses its shared workspace resolver and bounded native-process runner.

`mcp-lab infra status` reports facts about the current process namespace, including interfaces and default IPv4 routes. `mcp-lab infra docker` lists limited container metadata over the configured SSH Docker context. Neither command changes the host or probes arbitrary network targets. Compose Core has no Docker socket mount and reports its own container namespace. Only the Broker receives access to the Docker socket for isolated execution.

For Docker inventory, configure a Docker context with an `ssh://` endpoint on the machine that runs the MCP process, then set `MCP_LAB_DOCKER_CONTEXT` to that context name. Compose Core is offline, so it cannot reach that SSH context and reports inventory unavailable rather than using the Broker's socket. The image includes a pinned Docker CLI client, but that does not grant daemon access; run MCP Lab natively when this optional integration is needed.

~~~sh
MCP_LAB_DOCKER_CONTEXT=deployment-host mcp-lab infra docker
~~~

See the [roadmap](../ROADMAP.md) for verified runs and remaining qualification.

## Local state and workspaces

In a native checkout, MCP Lab defaults to `.state/registry/state.sqlite3`.
An existing XDG database remains in use when no local registry has been
selected. Outside a checkout the registry directory defaults to
`${XDG_STATE_HOME:-$HOME/.local/state}/mcp-lab`. Set `MCP_LAB_STATE_DIR`
to an absolute directory to override either default.

The SQLite registry in this revision uses schema v10. Schema v9 introduced
workspace Git anchors and private specification bindings; v10 adds indexes
for runs by workspace and events by run. SSH credentials remain outside
SQLite, and Git ignores the checkout's `.state` directory.

Compose bind-mounts the host directory `MCP_LAB_STATE_ROOT` at the same
absolute path in Core and Broker, defaulting to `/var/lib/mcp-lab/.state`.
Both services use `${MCP_LAB_STATE_ROOT}/registry` for their registry state.

Register workspaces explicitly:

~~~sh
mcp-lab workspace add my-project /absolute/path/to/project
mcp-lab workspace list  # copy the registered workspace ID
mcp-lab workspace remove <workspace-id>  # preview dependencies only
mcp-lab workspace rename <workspace-id> new-name --confirm-name my-project
mcp-lab workspace remove <workspace-id> --confirm-name new-name
mcp-lab --root /path/to/mcp-lab codebase index <workspace-id> --coverage-path src/main.py
mcp-lab --root /path/to/mcp-lab codebase status <workspace-id> --coverage-path src/main.py --require-fresh
~~~

For specification commands and archive confirmation, see the [OpenSpec CLI guide](openspec.md). MCP Lab never automatically imports old project registrations or scans the filesystem to reconstruct them.

### Keeping a project's identity

Use the name, display prefix and path from `workspace_list` to select a workspace.
Pass its full `id` to workspace tools. A project's own `id` is separate from
its `workspace_id`. Renaming or moving the checkout keeps both identities.
New projects keep Beads and OpenSpec under private state by workspace ID.
No manual setup of either directory in source is needed.

An older checkout that still keeps `.beads` or `openspec` inside the source can
be relocated without changing its identity. Preview first, then confirm with the
digest; the originals are moved aside into quarantine, never deleted.

~~~sh
mcp-lab workspace store-migrate WORKSPACE_ID
mcp-lab workspace store-migrate WORKSPACE_ID --confirm-preview REVIEWED_SHA256
mcp-lab workspace store-status WORKSPACE_ID
mcp-lab workspace store-rollback WORKSPACE_ID --confirm
~~~

The MCP equivalents are `workspace_store_migration_preview`,
`workspace_store_migrate`, `workspace_migration_status` and
`workspace_migration_rollback`. A preview records the workspace UUID, project
association and Git anchor; a stale digest, a competing store or an existing
migration blocks the apply. Rollback restores the originals and the recorded
binding only while the private copy and the quarantined directory are unchanged
since the migration.

When a registered path disappears, keep the registration. Select an existing
ordinary Git checkout inside the configured catalog. Leave any broken copy
somewhere safe outside the original path. Preview the replacement first.

~~~sh
mcp-lab workspace repair WORKSPACE_ID NEW_CATALOG_PATH
mcp-lab workspace repair WORKSPACE_ID NEW_CATALOG_PATH --confirm-preview REVIEWED_SHA256
~~~

The full MCP equivalents are `workspace_repair_preview` and `workspace_repair`.
Review the old and new paths, name, full ID, Git commit and evidence before
confirming. Check `spec_revision` for private specifications. Any change to
that revision requires a new preview. A conflicting Git history, a target registered
elsewhere or active work blocks repair. If a legacy registration has neither
a recorded commit nor a bound remote, separate approval is required through
`--allow-unverified` or `allow_unverified=true`. This cannot override a mismatch.
Repair updates the registry only. Reindex the new source location before
using Codebase Memory. A lost registry requires a backup.

Use `project move` for a present, writable checkout on the same filesystem.
Linked worktrees and projects with nested registrations require separate
handling. For read-only catalogs, relocate or recover the files on the host
first and use the repair preview. Never unregister just to fix a path.

### Attach a Git project

~~~sh
mcp-lab project attach local-tool --path /absolute/path/to/local-tool
mcp-lab project attach remote-tool --repo owner/remote-tool
mcp-lab project attach team-tool --path /absolute/path/to/team-tool --repo owner/team-tool --remote origin
mcp-lab project list
~~~

Call `project_discover(query)` to find Git roots inside the directory selected by `MCP_LAB_PROJECTS_ROOT`. Search matches relative paths and existing project names. Select the desired result and pass its name and path to `project_attach(name, path)`. Discovery and listing are available on every connection. Attachment reuses the same SQLite registry as the CLI.

For an authenticated client that only needs catalog-scoped project attachment, start the canonical server with `mcp-lab server run --project-management`. This profile permits project attachment and bounded metadata reads (including workspace Git status), but denies source-file content reads and every other write while preserving the shared tool catalog. Catalog traversal covers two levels and skips hidden entries, symlinks and linked Git metadata. Remote-only and hybrid attachment remain CLI operations.

The local path may be the root of any Git repository. The GitHub connection uses an explicit owner and repository, with no checkout required to inspect it. Hybrid checks the selected local remote's fetch and push URLs before running work. A local or GitHub attachment can be promoted to hybrid by supplying the missing identity under the same name.

### Qualifying a reviewed release

Ask the operator to choose local or GitHub CI when the request is ambiguous. Use the reviewed run ID, its base commit, the published head and the approved tree. Supply full object IDs from the same Git object format.

```sh
experiments/core-rs/target/debug/release-reviewed --ci local --run-id "$RUN" --base "$BASE" --head "$HEAD_SHA" --tree "$TREE"
experiments/core-rs/target/debug/release-reviewed --ci github --run-id "$RUN" --base "$BASE" --head "$HEAD_SHA" --tree "$TREE"
```

Local mode checks a trusted, clean checkout before and after unittest discovery. The published head must match the supplied tree and have the supplied base as its only parent. At least one test must succeed. Tests use temporary state and run with the current user's permissions. Use an isolated Worker for untrusted candidates. Local success covers the test suite only. Packaging, Docker acceptance and secret scanning remain separate checks.

GitHub mode defaults to inspection of the PR for this run against main on the validated origin. Request confirmation for each action. Append `--confirm-merge` to advance a green PR, then rerun inspection until both push workflows are green on the merge. Use `--confirm-sync` to fast-forward a clean checkout. On the operator host run the GitHub command again with `--confirm-deploy` only after a separate rollout confirmation. Run it outside Core so replacing Core cannot terminate the controller. Configure the Compose selection in the deployment checkout's private .env. Save its JSON receipt with the run. If a rollout is interrupted, check running image and update history before retrying.

For concurrent chats use a separate logical session per chat, combine approved trees on the same base and submit the result for a new check and review. If main moves, pause delivery and requalify the new tree.

A budget of four CPUs permits up to sixteen 0.25 CPU reservations when the approved profiles, memory, disk, descriptors and PID limits allow it. Set `MCP_LAB_MAX_WORKER_CPUS=4` for that aggregate budget. Leave the automatic defaults to use host-based admission. The value in `effective_worker_slots` describes standard workers, not throughput.

### Attaching a GitHub workspace

Use the GitHub CLI on the same host as the MCP Lab operator CLI. Log in with `gh auth login --hostname github.com --web` if you do not already have an authenticated session. To inspect the MCP Lab repository:

~~~sh
mcp-lab project attach mcp-lab-github --repo "${GITHUB_OWNER:?set GITHUB_OWNER}/mcp-lab"
mcp-lab project github PROJECT_ID --section repository
mcp-lab project github PROJECT_ID --section pulls --limit 5
~~~

Use the ID returned by the attach command. The first read verifies repository access. Use `--limit` to request fewer rows directly from GitHub for lists such as pull requests or Actions. Attach a checkout with `--path` and the same project name to enable local workflow runs.

GitHub authentication stays with `gh` on the operator host. The offline MCP Compose service and ChatGPT tunnel remain available separately. A host CLI uses its own SQLite registry unless explicitly configured to share a compatible state location.


### Verify a local change

~~~sh
mcp-lab workflow start --workspace-id <workspace-id> \
  --request "Improve the parser error message" \
  --check /usr/bin/python3 -m unittest discover -s tests -t .
mcp-lab workflow resume <run-id> --patch /path/to/candidate.patch
mcp-lab workflow status <run-id>
~~~

Put `--check` last and use a trusted, absolute executable path. The run records the committed Git revision and verifies a candidate in a separate clone. A passing run shows the local result patch and the attempt directory containing the check output. Use `resume` without a patch to repeat the last saved candidate, or pass a replacement patch after a failure. The run allows three attempts.

To supply a candidate from a local agent, pass `--executor /path/to/trusted-adapter` to `start` (before `--check`) or `resume`. The adapter reads the request from `MCP_LAB_REQUEST_FILE`, writes a Git patch to stdout and leaves the checkout untouched. The clone isolates Git state. An executable and its tests still run with the operator's OS permissions.

### Review and optionally open a draft PR

~~~sh
mcp-lab workflow review <run-id> --reviewer /path/to/trusted-reviewer
mcp-lab workflow publish <run-id> --repo owner/project --base main --confirm
mcp-lab workflow reconcile <run-id>
mcp-lab workflow ci <run-id> --require-check "tests"
~~~

The reviewer works in a fresh checkout of the tested patch and receives `MCP_LAB_REQUEST_FILE` and `MCP_LAB_PATCH_FILE`. It returns JSON with `decision` set to `approved` or `changes_requested`, plus a non-empty `summary`. If changes are requested, submit a new patch through `resume` and run review again after it passes checks.

For the MCP developer workflow, set `MCP_LAB_REVIEWER` to an absolute executable path present in the selected worker image. Compose passes this optional value through but supplies no default; the reviewer runs in the isolated review checkout with the same request/patch file inputs. `dev_review` fails closed when it is unset. Do not use a host-only path or a placeholder.

GitHub publication requires an authenticated `gh` CLI and write access to the selected repository. Run it from the host or a network-enabled environment with `gh` available. The destination branch must still match the recorded base. MCP Lab publishes a branch and draft PR; the same verified tree on the same base and destination reuses the same change branch.

For a local-only workspace, ChatGPT calls `dev_publish_local` after the user confirms the preview. The broker creates `mcp-lab/run-<run-id>-attempt-<attempt-id>` from the exact verified tree. It writes Git objects and one new branch ref only: it does not switch branches or modify the user's worktree or index. It refuses a moved base HEAD and candidate paths that overlap dirty, untracked or ignored files.

A local publication receipt is not a merge receipt. If the task requires
integration, use a separately authorized local Git operation on the intended
target branch. Check that the working tree is clean, the published ref still
names the recorded commit, and that commit has the reviewed tree. Fast-forward
to the **recorded commit ID** with `git merge --ff-only`, not a mutable branch
name. If a fast-forward is impossible, review and verify the combined result
before changing the intended target. Independently confirm that the recorded
commit is included in the target before closing the original Bead. The generic
`dev_complete` gates on verification and review; it does not infer a local
merge from publication. Tasks whose intended result is verification only do
not have to create a branch or contact GitHub.

The broker service must have `MCP_LAB_PROJECTS_ROOT` set to the same registered project catalog as Core. Grant its UID (default 65532) write access only to Git metadata, once per catalog:

```sh
sudo bash scripts/grant-git-publish-acl.sh /path/to/project-catalog
```

The script touches only each repository's `.git/objects`, `.git/refs` and `.git/logs` (plus read/traverse access to the Git metadata root); it does not grant write access to project files or the user's index. Install the `acl` package if `setfacl` is unavailable. Request text and reviewer logs stay in local state. Verification and review use disposable checkouts that are removed after use.

## Install and run

Source installation requires Python 3.12 or 3.13 and uv 0.13.16. Use the checked-in dependency lock to reproduce the runtime.

~~~sh
uv sync --locked --no-dev
. .venv/bin/activate
mcp-lab --version
mcp-lab status
mcp-lab bootstrap --profile developer
mcp-lab components list
mcp-lab components health
mcp-lab server run
~~~

The component bootstrap installs pinned Beads, OpenSpec and Codebase Memory candidates into project-local state after checksum verification. It already stages the manifest-pinned versions, so the quick-start sequence does not repeat `components install` or `components activate`; use those commands only for an explicit version change. Superpowers remains agent-side; it is not installed as a daemon. Installation alone does not mean a component is activated or qualified. Codebase Memory cache and index receipts remain in ignored product-local state; indexing requires a clean Git root and explicit coverage paths.

New component payloads and receipts are stored under the selected checkout's `.state/components/`, separate from the SQLite registry at `.state/registry/state.sqlite3`. Inventory prefers bundled payloads, then project-local installs, then valid legacy installs under the configured registry state. Legacy files are read in place; MCP Lab does not move or delete them.

`mcp-lab components install <component> --version <version>` stages only an exact version from the checked-in catalog; it leaves the active executable unchanged. `components activate` requires `--confirm`, a valid trusted receipt and a successful fixed version probe before the SQLite active-version record changes. `components rollback` also requires `--confirm` and repeats the health check for the previous catalogued version. `components health [beads|openspec|codebase-memory]` checks the active version's receipt and binary digest, then runs its fixed version command through the shared process runner with a 15-second deadline and an 8 KiB output limit. Neither receipts nor SQLite can authorize a version absent from the trusted manifest.

The server uses MCP stdio. Protocol messages go to stdout and diagnostics go to stderr.

CI inspection reads GitHub check runs for the stored delivery commit and checks the PR head again before reporting a pass. Supply each required check name with `--require-check`. Without configured names the command reports observations only.

### Isolated Docker Compose runtime

~~~sh
docker compose build mcp
docker compose run --rm -T mcp status
docker compose run --rm -T mcp server run
~~~

Use the last command as the MCP client's stdio transport. Core runs as UID 65532 with a read-only root filesystem, a writable [state bind mount](#local-state-and-workspaces), no network and no exposed ports. The image already bundles Beads, OpenSpec and Codebase Memory.

For a private ChatGPT connection, run the official `tunnel-client` on the host and use `mcp-lab server run --read-only` as its stdio command. If using Compose, the equivalent command is `docker compose exec -T mcp mcp-lab server run --read-only` from the directory containing the Compose file. The tunnel client uses a Platform Tunnel ID and a runtime API key with tunnel access. In ChatGPT, select that Tunnel ID in the workspace's custom MCP connection. [OpenAI setup guide](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)

For project management, use a standalone authenticated connection with `mcp-lab server run --project-management` as its stdio command. In the Compose deployment the command is `docker compose exec -T mcp mcp-lab server run --project-management`. Refresh the client tool catalog after configuring this profile and confirm that the same canonical catalog remains visible, `project_attach` succeeds for an approved catalog entry, and other state-changing tools are denied.

Existing launch flags `--read-only` and `--project-management` preserve the authorization ceiling for old connections, and the catalog is identical across connections. [Workflow and operator setup](mcp-workflow.md)

The base Compose file bind-mounts the project catalog into both services at its identical absolute path. Set `MCP_LAB_PROJECTS_ROOT` to override the default `${MCP_LAB_STATE_ROOT}/projects`. The [deployment-host overlay](#deployment-host-specific-compose-override) makes Core's catalog bind read-only; the generic Compose file does not. Project registration stores metadata. Code indexing is a separate, explicit operation.

## Architecture

- One small MCP Core; no generic gateway or second tool registry.
- Native upstream interfaces for Beads, OpenSpec and Codebase Memory.
- One shared bounded process runner and registered-workspace resolver for native adapters.
- Superpowers remains an agent-side plugin/skills package, not a daemon.
- Explicitly selected workspaces; no automatic registration of historical projects.
- No external Home Lab registry, API or project-management dependency.
- Read-only infrastructure operations first; privileged changes require a separate named-operation boundary and explicit confirmation.

See the [architecture](architecture.md), [OpenSpec CLI guide](openspec.md), [product vision](product-vision.md), [performance notes](performance.md) and [infrastructure targets](infrastructure.md).

### Recoverable offline Docker runs

Build a local worker image with `docker build -t mcp-lab-worker:local .`. Run the coordinator CLI as a non-root user on the Docker host with access to the local Docker daemon. Commands and their dependencies must be available inside the worker image or in the checked-out project. The queue and logs live under `MCP_LAB_STATE_DIR`.

```sh
mcp-lab workflow start --project-id PROJECT_ID --request 'Verify this change' \
  --worker-image mcp-lab-worker:local --queue --patch /path/to/change.patch \
  --check /usr/local/bin/python -m unittest discover
mcp-lab workflow worker
```

After a Beads-admitted run passes verification and an independent reviewer approves its exact tree, run `mcp-lab workflow complete-task RUN_ID` to close the original Beads task with the run and tree as evidence. Retrying the command reconciles an already recorded matching outcome. A task closed for a different reason is left untouched.

Use `mcp-lab workflow cancel <run-id>` to cancel a waiting run and `workflow retry <run-id>` to requeue a failed Docker run within its original attempt limit. Use `mcp-lab workflow list` to see recent runs and `workflow status <run-id>` to inspect one. Queued runs become visible after their inputs are saved. Add `--request-key` to make repeated submissions in the same workspace return the original run. Reusing the key with different inputs fails. Each state directory admits one coordinator. By default it derives the number of concurrent Docker executions from the host's CPU, memory and disk capacity, recomputed every dispatch cycle, so concurrency grows and shrinks without restarting the coordinator; pass `workflow worker --jobs N` for an explicit desired maximum that admission control still bounds by the available resources. Operator-approved MCP test profiles may set fractional `cpus` and `memory_bytes`. Compose budgets are configurable with `MCP_LAB_MAX_WORKERS`, `MCP_LAB_BROKER_MAX_CONNECTIONS`, `MCP_LAB_MAX_WORKER_CPUS`, `MCP_LAB_MAX_WORKER_MEMORY_MIB` and `MCP_LAB_MAX_WORKER_PIDS`. All five budget/limit settings default to 0 (automatic; no Worker count ceiling). CPU, memory and PID aggregate budgets are detected at Broker startup, with a live conservative host memory admission guard and a process descriptor budget; operators may explicitly restrict resources or set the legacy count override.  `effective_worker_slots` remains a standard-Worker equivalent, not a count for every profile. One execution thread exists per actively running task and none for queued tasks; there is no fixed concurrency constant in source. Each container has a limit of 1 CPU and 512 MiB of memory by default; a queued run may declare individual CPU, memory and timeout budgets with `workflow start --resource-cpus`, `--resource-memory-mb` and `--resource-timeout-seconds`, which are admitted against the real resources and applied to its container. A run that does not fit is retried on later dispatch cycles while fitting runs can backfill. For a queued job that fits apart from CPUs allocated by this coordinator, the opt-in [worker backfill limit](../CONFIGURATION.md#automatic-worker-concurrency) bounds how many other runs can start ahead of it before the coordinator lets its active runs finish without refilling. Runs stay queued while capacity is exhausted instead of failing (temporary Broker refusal preserves the submitted candidate with bounded retry backoff), and unknown memory or disk capacity limits dispatch to one run at a time. If only CPU capacity is unknown, the fallback is one CPU of total work, so smaller approved profiles can still run concurrently. The dispatcher resumes scanning after capacity frees instead of rereading the waiting tail while no profile can fit. SIGINT/SIGTERM stop new dispatch and let in-flight runs finish. Restart the worker command against the same state directory to recover an interrupted run. It retries the saved patch, or reruns the recorded executor if interruption occurred before it emitted a patch. `workflow worker --once` consumes one scan of the Docker queue and returns a nonzero exit code if any processed run fails. An explicit `workflow review` for a Docker run also uses the chosen image. Build a worker image containing the reviewer or point to its executable in the checkout. The coordinator retains control of the Git source, artifacts and database. Each executable stage gets a disposable copy of the checkout inside a resource-limited container without network access.


If draft publication loses its response, `mcp-lab workflow list` shows pending publication intents. Run `workflow reconcile RUN_ID` to look for the matching pull request and record its URL using GitHub reads. It exits with status 1 while the intent is pending. Publishing again requires `--confirm`.

Use `mcp-lab doctor` on the operator host for explained findings: CPU, disk, state directory, Docker availability, service and Core reachability, each stating what was checked, where it ran, why it warns, whether it is a real problem and what to do. `mcp-lab status` reports the layered host/container/component picture and never reports an unreachable Core as healthy.

To qualify a prebuilt image with fresh product state and no network, run `MCP_LAB_IMAGE=mcp-lab:local bash scripts/ci/accept_clean_room.sh` on a native Docker host. It checks the engine and image architectures match, boots with a disposable state volume, verifies the bundled component health, and checks the MCP STDIO catalog with a read-only connection using the SDK inside the image. It does not build or download the image. Native ARM64 qualification requires an ARM64 Docker Engine.

Back up and restore with ordinary commands — `mcp-lab backup create`, `backup list`, `backup verify` and `mcp-lab restore <backup-id>` — with no manual chown/chmod, env edits or full-stack stop; on a Docker deployment the host CLI runs them inside the Core container as the state owner. See [backup and recovery](recovery.md) and [BACKUP_RESTORE.md](../BACKUP_RESTORE.md) for the tested procedure and rollback.

For a confirmed Compose update from a clean checkout, run `scripts/compose-update.sh --confirm`. It builds a candidate, rehearses the upgrade on a disposable volume, snapshots the active state, recreates the MCP service, and verifies Core and bundled component health. On a failed check it restores the prior image and snapshot. It retains the rollback image, state snapshot and a private update history in the persistent state volume.

### Self-contained image

Build the image once with `docker compose build`. The build verifies the pinned release archives and bundles the Beads, OpenSpec and Codebase Memory binaries with MCP Lab. An existing image starts with `docker compose up -d --no-build` and needs no native tool installation on the target host. Transfer a built image with `docker save` and `docker load` when the target is offline.

To rebuild using components already bundled in a trusted local MCP Lab image:

```sh
docker build --build-arg MCP_LAB_COMPONENTS_IMAGE=mcp-lab-worker:local \
  -t mcp-lab-worker:candidate .
```

The build reuses binaries with matching manifest pins and integrity receipts.
Missing or version-mismatched binaries are fetched from the pinned release.
A binary that fails its receipt's checksum or size check stops the build.

Every image build stamps its Git SHA into `/opt/mcp-lab/build.json` via the `MCP_LAB_GIT_SHA` build argument (`docker build --build-arg MCP_LAB_GIT_SHA=$(git rev-parse HEAD) .`; Compose reads the same variable from the environment, and `scripts/compose-update.sh` sets it from the checkout). `lab_status` reports `build_git_sha` from that stamp without a Git subprocess; `mcp-lab doctor` compares the stamp with the live checkout and reports `git_sha_drift`. An unstamped build honestly reports `unknown`.


`docker compose run --rm -T mcp components list` verifies the installed binaries against their receipts. The image keeps the binaries outside the deployment state directory. Beads keeps one native Dolt store per registered workspace. Existing `<workspace>/.beads` stores are reused; when a workspace has no local store, the first task creation provisions a private external store under `beads/<workspace-id>` in MCP Lab's private state directory using `BEADS_DIR` and Beads `--stealth`. This works with a read-only source checkout and does not add Git hooks or agent files. Superpowers is loaded by the operator's agent harness.

### Deployment-host-specific Compose override

The host-specific Compose file is opt-in so a generic checkout never auto-loads
paths from another machine. On the prepared deployment host, export this before running
Compose commands or `scripts/compose-update.sh`:

```sh
export COMPOSE_FILE="$PWD/compose.yaml:$PWD/deploy/compose.minipc.yaml"
```

The override retains the existing MCP Lab task store under
`<registered-checkout>/.beads`. Install and enable
`deploy/mcp-lab-beads-access.service` after initializing Beads and its gate
files as the checkout owner. The unit requires Linux ID-mapped bind support and
maps the designated host owner (1000) to the Core's UID/GID (65532). Verify the
unit before starting Core. Stop Core before removing the mapping or restoring
the task store. This narrow ID-mapped bind is retained only for the existing
deployment host; other workspaces use private external stores and need no
per-project host mount.

### Repository-managed developer profile

[`versions/components.lock.json`](../versions/components.lock.json) pins Beads, OpenSpec, Codebase Memory and Superpowers. The native binaries are downloaded and verified by the installer. Superpowers is configured in the selected agent harness using the source revision from the lock file. BMad Loop evaluation is tracked in Beads until a qualification run supports an adoption decision.

From the MCP Lab Git checkout, after installing the CLI:

```bash
mcp-lab --root "$PWD" bootstrap --profile developer
mcp-lab --root "$PWD" components list
bash scripts/init-beads.sh
```

The last command initializes the checkout's [.beads policy](../.beads/config.yaml) and imports the [initial engineering backlog](../.beads/bootstrap.jsonl) once. Run it in the designated writable engineering checkout. Beads retains subsequent task changes in its local Dolt store. See [the Beads repository notes](../.beads/README.md).

### Beads tasks

Register a workspace and install the pinned Beads component into the MCP Lab root. Existing local `.beads` stores are reused. If absent, the first ChatGPT-created task provisions a private external store under MCP Lab state, isolated by workspace ID; read-only task listing never creates a store. A queued workflow can use a Beads ID as its workspace-scoped request key. Run receipts, confirmed local branch publications and confirmed draft PRs carry the task ID and any supplied OpenSpec change.

| Operation | Command or flags |
| --- | --- |
| Inspect a task and its run | `workflow task TASK-ID --project-id PROJECT_ID` |
| Link an explicit request | `workflow start --request TEXT --beads-task TASK-ID --queue …` |
| Queue a selected ready task | `workflow start --from-beads --beads-task TASK-ID --queue …` |
| Choose and queue one ready task | `workflow start --next-beads --queue …` |
| Let an idle worker pull tasks | `workflow worker --pull-beads PROJECT_ID --worker-image IMAGE --executor /path/in/image --check /path/in/image` |

Automatic selection uses Beads priority and task ID, skipping tasks with existing runs. Workers verify readiness again before starting an attempt. A blocked run stays queued and exposes its next check time in `workflow status`. Readiness checks and idle pulls back off for 30 seconds. Runnable SQLite work retains priority over pulls from Beads.

### Personal document collections (opt-in)

Personal documents can live outside Git workspaces. MCP Lab does not scan the home directory or infer document roots. Configure an explicit JSON allowlist; without it, `documents_collections` returns an empty list:

~~~sh
export MCP_LAB_DOCUMENT_COLLECTIONS_JSON='{"personal":"/srv/mcp-lab/shared-notes","research":"/mnt/shared/research"}'
mcp-lab documents collections
mcp-lab documents list personal
mcp-lab documents read personal notes.md
~~~

The same service backs the CLI and MCP tools `documents_collections`, `documents_list` and `documents_read`. Only direct-child metadata is listed (no recursive walk); reads are limited to regular, single-link UTF-8 text files up to 256 KiB. Hidden, credential, metadata and unsupported binary paths are refused. Document bodies are returned only to the requesting CLI/MCP client and are not written into Beads, workflow events, task notes or execution receipts. Only the full MCP profile can access configured collections. Both restricted profiles see the tool catalog and are denied at invocation. Share a dedicated directory containing only intended documents. File name filters cannot detect secrets in arbitrary text.

For Docker Core, set `MCP_LAB_DOCUMENTS_HOST_DIR` to an absolute host directory, configure collection IDs as container paths under `/run/mcp-lab-documents`, and select `deploy/compose.personal-documents.yaml` in `COMPOSE_FILE`. The overlay mounts that directory read-only into Core only and does not expose documents to the Broker.

Only direct child directories of the mount or their descendants can be configured as roots in Compose. Symlinks and overlapping roots are rejected. Set a maximum of 16 collections. Each listing returns at most 200 names and examines at most 5,000 entries.
