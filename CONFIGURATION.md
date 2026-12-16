# MCP Lab — Configuration

All deployment configuration lives in `.env` at the checkout root (created by
`./mcp-lab install` from [.env.example](.env.example); gitignored). Compose
reads it automatically.

## Variables

| Variable | Default | Purpose |
|---|---|---|
| `MCP_LAB_IMAGE` | `mcp-lab:local` | Image reference for Core, Broker and Workers. Never a floating `latest`. |
| `MCP_LAB_WORKER_IMAGES_JSON` | empty | Optional Broker-only JSON array of additional exact prebuilt worker images. |
| `MCP_LAB_GIT_SHA` | checkout HEAD | Build identity stamp reported by `lab_status.build_git_sha`. |
| `MCP_LAB_STATE_ROOT` | `/var/lib/mcp-lab/.state` | Host state root (registry, Broker data, worker staging, sockets). Bind-mounted at the identical path in Core and Broker — do not change after first install without migrating. |
| `MCP_LAB_DOCKER_SOCKET` | `/var/run/docker.sock` | Host Docker socket the Broker drives. |
| `MCP_LAB_DOCKER_ENDPOINT` | `unix:///var/run/docker.sock` | Docker endpoint inside the Broker container. |
| `MCP_LAB_DOCKER_GID` | `0` | Host GID of the socket's group; the non-root Broker joins it. Installer detects it. |
| `MCP_LAB_STATE_GID` | `65532` | GID owning the state root; the Broker joins it as its staging group. Installer writes the detected value. |
| `MCP_LAB_WORKER_USER` | `65532:65532` | UID:GID for worker containers. |
| `MCP_LAB_WORKER_BACKFILL_LIMIT` | `0` | Maximum additional starts ahead of one runnable profile blocked only by active CPU allocations. Zero leaves backfill unlimited. |
| `MCP_LAB_TEST_PROFILES_JSON` | empty | Operator-owned worker profile allowlist (JSON). Without it `dev_claim` fails closed. |
| `MCP_LAB_DEFAULT_TEST_PROFILE` | empty | Global default approved test profile. |
| `MCP_LAB_WORKSPACE_TEST_PROFILES_JSON` | empty | Operator-owned JSON map from registered workspace UUID to approved default profile ID. Explicit approved selections still work; no repo-controlled argv is executed. |
| `MCP_LAB_REVIEWER` | empty | Absolute path of the independent reviewer inside the worker image. |
| `MCP_LAB_PROJECTS_ROOT` | empty | Registered-project catalog root for local Git publication. |
| `MCP_LAB_DOCKER_CONTEXT` | empty | Docker context name (ssh:// endpoint) for the read-only `docker_inventory` integration. |
| `MCP_LAB_DOCKER_CONTEXTS` | empty | Comma-separated context list; same semantics as the singular variable. |
| `MCP_LAB_GIT_SAFE_COUNT/KEY_0/VALUE_0` | empty | Targeted Git `safe.directory` exceptions passed through to Core/Broker for repositories owned by another user. |

## Worker test profiles

`MCP_LAB_TEST_PROFILES_JSON` maps profile IDs to fixed argv checks:

```json
{"python-unit": {"worker_image": "mcp-lab:local",
  "check": ["/opt/mcp-lab/.venv/bin/python", "-c", "import sys,unittest; sys.path.insert(0,'src'); suite=unittest.defaultTestLoader.discover('tests'); result=unittest.TextTestRunner(verbosity=2).run(suite); sys.exit(not result.wasSuccessful())"]}}
```

The agent selects only a profile ID; the Broker independently enforces the
image allowlist and resource limits. Profiles accept optional `memory_bytes`
and `timeout_seconds` (1–3600 seconds, also subject to Broker limits), including
during review. For example, an operator can map workspace IDs to separate
prebuilt Rust, Node or Python profiles using
`MCP_LAB_WORKSPACE_TEST_PROFILES_JSON={"workspace-id":"rust-tests"}`.
`dev_test_profiles(workspace_id=...)` reports the effective default.
An explicit profile takes precedence. Reclaims keep the original execution
identity and reject profiles removed or changed by the operator.

Worker images must be operator-allowlisted and already present in the Broker's
Docker engine, include the existing Python/Git/timeout bootstrap and configured
reviewer, and provide offline dependencies. No arbitrary repository-defined
commands, automatic pulls, network or host Docker socket are granted. A longer
worker budget does not guarantee a long synchronous MCP call survives; recovery
continues using the existing run ID and status APIs. Failed check excerpts
recognize bounded Rust, pytest and npm summaries without exposing raw logs.

## Automatic worker concurrency

`workflow worker --jobs 0` (the Compose default) uses available resources
instead of a fixed worker count. The coordinator fills slots with submitted
work whose profile fits the remaining CPU and memory budget, disk space,
PID budget and descriptor limits. The Broker independently enforces actual
admission. `MCP_LAB_MAX_WORKERS=0` adds no operator-imposed worker-count limit;
a positive value caps the whole Broker. A single coordinator handles each
state directory. Do not start extra coordinators to increase concurrency.

The host-advertised worker count is for standard-size jobs, not a promise for
every profile. Mixed profiles can fit a different number. On an installation
with one available CPU the auto budget admits one standard CPU-sized worker
when other resources fit; a quota below one CPU is never rounded up. Choose
an operator-approved fractional `cpus` profile when a smaller quota requires
it. An open Bead or a run waiting for a candidate is not submitted work.

Backfill is unlimited by default to keep using every slot when work fits.
Set `MCP_LAB_WORKER_BACKFILL_LIMIT=8` in `.env` or the worker's environment if
you want a CPU-wide job to wait behind at most eight additional starts.
The dispatcher only pauses refills when releasing active CPU allocations
could let that job fit and its other resources already fit. Pausing may leave
some CPUs idle while running checks finish; it never stops those checks.
This protects against starvation caused by this coordinator's CPU scheduling,
not sustained memory pressure, changing capacity or work submitted
independently to the Broker.

## Additional worker images

The Compose Broker always receives the existing `--image MCP_LAB_IMAGE`.
Set `MCP_LAB_WORKER_IMAGES_JSON` to an optional JSON array of exact additional
image references, for example `["workers/rust:1","workers/node:22"]`. The
operator must build or load the images beforehand and separately define
matching approved test profiles. Both the generic Compose deployment and its
machine-specific override inherit this Broker-only environment setting. Repeated CLI
`--image` flags still work; duplicates are removed. A missing or empty array
adds nothing; invalid configuration stops startup instead of broadening access.
There are no wildcard grants or automatic pulls. Prefer digest-pinned images.
Each image must satisfy the existing isolated worker bootstrap (Python, Git,
timeout) and contain its test dependencies and trusted reviewer. This setting
does not install dependencies or change resource limits, worker isolation,
or the requirement for independent review.

## Compose overrides

`compose.yaml` is the generic deployment. `deploy/compose.minipc.yaml` is an
opt-in machine-specific override (fixed catalog root, rootless daemon socket,
dedicated GIDs) enabled with:

```bash
export COMPOSE_FILE=compose.yaml:deploy/compose.minipc.yaml
```

A generic checkout never loads it automatically.

## State layout

Under `MCP_LAB_STATE_ROOT`: `registry/` (SQLite + component receipts),
`broker/` (intents, audit), `run/broker.sock`, `broker-home/`,
`broker-staging/`, `codebase-memory/`, backups and update history. Owner-only
or group-traversable as required by each consumer; never committed to Git.
