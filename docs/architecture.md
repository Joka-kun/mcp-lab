# Architecture

## Decision

MCP Lab is a modular monolith with one canonical MCP server, the official OpenAI tunnel-client and a thin operator CLI. Docker Compose is the application deployment and lifecycle boundary.

The MCP server owns tools, schemas and application logic. The official tunnel-client owns tunnel authentication, polling, response delivery and ChatGPT transport. Local agents connect directly to the same MCP server over standard MCP stdio.

## Runtime topology

~~~text
Host
  Docker Engine + Compose
  bin/mcp-lab (host lifecycle adapter)
       |
       v
Project-local Compose project
  CLI job -------- setup / doctor / migration / verify
  tunnel service - official tunnel-client
                       | stdio
                       v
                   canonical MCP server
                       ^
                       |
  agent job --------- stdio MCP clients
~~~

No custom gateway, agent-runtime process, database, Redis, message broker, UI or HTTP listener is required for the initial architecture.

## Host/container boundary

| Component | Owns | Must not own |
|---|---|---|
| Host launcher | Resolve this checkout's root; initialize project-local paths; enforce the command allowlist; invoke scoped Compose operations; inspect host Docker metadata for duplicate Tunnel IDs | Python application logic, MCP protocol, tunnel-client process, global Docker cleanup |
| Docker Compose | Build, start, stop and inspect only this project | Other Compose projects or global Docker cleanup |
| CLI container | Setup, config, diagnostics and MCP verification | Host Python, host HOME, Docker socket, migration-only tooling |
| Tunnel container | Official tunnel-client and its stdio MCP child | A second MCP implementation or another tunnel process for the same Tunnel ID |
| Agent job | Ephemeral stdio MCP process with server-only env/file secrets | OpenAI Runtime API Key or a separate gateway |
| Maintenance image | Offline source qualification/staging and candidate checks; Gitleaks | Runtime credentials, network access, active-runtime writes |

The launcher must not depend on the caller's current working directory. It resolves the repository root from its own location and passes that root explicitly to Docker Compose. The Compose project identity must be deterministic and scoped to this checkout.

## Project-local filesystem contract

All application-owned writable files stay under the selected project folder:

- .state/config.json: non-secret config.
- .state/data/: mutable application state.
- .state/logs/: application logs.
- .state/home/ and XDG paths: container home/config/cache paths.
- .secrets/runtime-api-key: OpenAI Runtime API Key, mode 0600.
- .secrets/server.env: server-only environment variables, mode 0600; injected into CLI/tunnel/agent.
- .secrets/server/: server-only file credentials, mode 0700; mounted read-only into tunnel and agent.

The default runtime image contains the operator CLI, tunnel-client and MCP verifier only. Offline migration/candidate qualification and Gitleaks live in explicitly built maintenance/candidate-build stages. The intermediate `migration-build` stage retains pip and Gitleaks while it validates a candidate; the final migration image removes pip/ensurepip but retains Gitleaks for source scans, and the final candidate removes pip/ensurepip and Gitleaks after dependency installation. The tunnel container receives the OpenAI key as a read-only file at `/run/secrets/runtime-api-key`; the config stores only the file reference `file:/run/secrets/runtime-api-key`. Server-only variables from `server.env` are injected into CLI/tunnel/agent, while file credentials are exposed at `/run/secrets/server`. The local agent receives only server credentials, never the OpenAI key. Only the CLI service has read/write access to the full `.secrets` directory.

The container must not write to /root, the host user's home, global ~/.config, or an unrelated project directory. Runtime modules with fixed absolute state paths must be adapted to a project-local configurable state root before production use.

Private config/secret publication is descriptor-relative: every parent component is opened with `O_DIRECTORY|O_NOFOLLOW`; `..` and symlink components are rejected. Missing directories are created at mode 0700. Existing group/world-writable directories are rejected unless sticky and owned by root or the current user. The final target must be a regular file owned by the current user. New content is written to a 0600 temporary file in the pinned directory, then atomically linked (create-only) or replaced, and the file and parent directory are fsynced. Existing parent permissions are preserved; the control plane never chmods an arbitrary caller-selected directory.

## Container security

Application code is copied into the image and is not shadowed by a checkout-wide bind mount. Only explicitly required state and secret subdirectories are mounted. This prevents the agent from reading the tunnel credential via `/workspace/.secrets/` and ensures that rebuilding the image is required to change its application code. The shared state and tunnel subprocess are not separate hostile-runtime trust boundaries.

- Run as the invoking host UID/GID, never as container root.
- Use a read-only container root filesystem where practical; mount only explicit project-local writable directories and a bounded temporary filesystem.
- Drop Linux capabilities and enable no-new-privileges.
- Do not use privileged mode, host networking, a Docker socket mount or public MCP ports.
- Do not mount the whole host home directory.
- Mount source and deployed runtime read-only only into offline migration jobs. Never execute the host deployment script in the container.
- Keep secrets out of images, Git, logs, command-line literals and root-level Compose interpolation .env files; use the scoped project-local .secrets layout.

The host wrapper may inspect Docker metadata and visible host processes to prevent a second active container from using the same Tunnel ID. The old in-container /proc-only guard is not sufficient across container namespaces. The POSIX launcher is a substantial host lifecycle adapter, not merely a dispatcher: it also owns path/state checks and one-off migration/candidate dispatch. Keep Docker/Compose and host-process inspection on the host; after source admission, remove migration-only dispatch from the friend-facing command surface and reassess the remaining launcher.

## Replaceable server binding

Local configuration contains only:
- Tunnel ID;
- Runtime API Key file reference;
- MCP server command as an argv array.

The official tunnel-client receives the configured server command. Replacing server.command must not change the Tunnel ID, Runtime API Key reference or ChatGPT connector.

A replacement server must pass initialize, tools/list and input-schema checks before the binding is saved. This protocol check calls no tools. Business-specific read-only smoke calls remain a separate, explicitly selected acceptance step.

## Local-agent interoperability

Stdio is the default transport because it requires no listening port. Generated local-agent entries launch an ephemeral Compose job that starts the same canonical server and forwards stdin/stdout. Changing server.command must not invalidate saved agent configuration.

For an agent on another LAN host, use SSH stdio to launch the same Compose job on the server. The remote project root is explicit; no HTTP port is opened.

The OpenAI tunnel is not required for local agents. They receive only server-specific env/file secrets and never receive the Runtime API Key.

## Runtime and dependency boundary

- Existing production MCP SDK remains pinned to v1.30.0 until the exact imported 41/42-tool runtime is qualified.
- MCP SDK v2.3.0 remains an isolated candidate. CI #285 passed the synthetic public-API grouped-facade/stdio/HTTP probe and the control-plane discovery-before-initialize sequence; a read-only scan found no MCP SDK `Context`-annotated tools in the selected source. The real 38 registrars and full 41/42-tool contract remain unqualified.
- The installed OpenAI tunnel-client v0.0.20 remains the initial container baseline; v0.0.22 remains a candidate pending isolated qualification.
- Pin container base images and downloaded binaries by immutable digest/SHA-256 for each supported architecture.
- Gitleaks remains pinned at 8.30.1 for source admission. It is present in the final maintenance image and the build-only candidate stage, but absent from the default runtime and final candidate image.
- The selected 51-module runtime source has no `pip`, `pip install` or `ensurepip` use (read-only scan, 2026-12-04). The final runtime target installs the admitted hash lock and runs `pip check` during image build, then removes `pip` and `ensurepip`. The final migration image also removes them while retaining Gitleaks; the final candidate removes them and Gitleaks after source scanning, installation and `pip check`. Only intermediate build stages retain pip. Runtime package installation is not an allowed product capability. This is an attack-surface reduction, not an image-size optimization: pip originates in the pinned Python base layer, so deleting it adds a whiteout rather than removing the bytes from the underlying image layer.

## Migration boundary

The current migration job is a read-only preflight. It receives source and deployed runtime roots as read-only mounts, has no network, has no writable project mount and no secret mount, and uses tmpfs /tmp for syntax and Gitleaks checks. It does not copy files, install dependencies, create manifests or publish Git. A separate copy-only stager is implemented and writes only inactive .migration/candidate-* snapshots. Candidate build and offline discovery comparison are implemented as separate commands; real-source qualification and promotion remain pending. Do not mount the Docker socket into an application container to orchestrate its own build.

## Implementation status

The Docker-first baseline is implemented on PR #2. The host launcher is shell-only; the Python operator CLI runs inside the pinned image. Compose defines one-shot CLI, long-running official tunnel-client, ephemeral stdio agent and read-only source migrator jobs. Each checkout gets a deterministic Compose project name and unique image tag derived from its resolved path.

The default runtime image contains the operator CLI, Python 3.12.16 candidate base, official tunnel-client v0.0.20 and MCP verifier. The final maintenance image contains Gitleaks 8.30.1 and offline migration/candidate scripts but no pip/ensurepip. The candidate build reuses the `migration-build` intermediate, installs the admitted hash lock, runs `pip check`, then removes pip/ensurepip and Gitleaks from the final candidate image. Independent download stages use the checksum-verifying Python-standard-library HTTPS fetcher; no curl or archive package is installed. The canonical MCP runtime is not yet imported. Its universal Python 3.12.16 hash lock is qualified and bound to the exact source freeze; the Dockerfile installs it only when the admitted runtime contains `server.py` and the lock. Production remains on Python 3.12.3 until the imported runtime passes the exact 41/42-tool acceptance contract.

CI #411 (`47419244903`) / Secret scan #762 (`47419245352`) passed on implementation head `d402b65`; CI #400 (`47417876891`) / Secret scan #751 (`47417876582`) passed on head `13cd5e2`; CI #390 (`47415295685`) / Secret scan #741 (`47415295651`) passed on docs head `307d2f8`; CI #388 (`47414724094`) / Secret scan #739 (`47414723891`) passed on docs head `2418635`; implementation head `d183319` passed CI #381 / Secret scan #732. Validation covered 163 unit tests, 16 pinned MCP SDK 1.30.0 stdio tests, the SDK 2.3.0 grouped-facade/stdio/HTTP probe, both image builds, Compose isolation, deterministic universal-lock generation and 29 binary wheels per Linux architecture, candidate-context rejection, checksum-verified tunnel-client/Gitleaks/uv downloads, no-follow private-write tests, executable-mode checks, the CA-bundle assertion, runtime/maintenance no-pip checks, maintenance import-origin checks, source/deployed/candidate descriptor-walk tests, host symlink-path rejection and AST-only registrar validation. The Docker base reuses the CA bundle supplied by the pinned Python slim image and performs no APT update/install. The final runtime removes `pip` and `ensurepip` after dependency verification. The final maintenance image removes `pip`/`ensurepip` while retaining Gitleaks; the final candidate removes `pip`/`ensurepip` and Gitleaks after source scanning and dependency installation. Runtime secret-file validation traverses parent directories with pinned `O_DIRECTORY|O_NOFOLLOW` descriptors, rejects symlinked ancestors and unsafe writable parents, and checks the final opened file descriptor for ownership, regular-file type, strict permissions and readability. Migration source/deployed/candidate reads use pinned directory descriptors and verify directory fingerprints; the host launcher rejects symlinked path components before bind mounting. `validate_registrations` consumes only the precompiled AST snapshot, eliminating its fallback filesystem read/parse path. The snapshot writer pins one output-directory descriptor, creates files with `O_EXCL|O_NOFOLLOW`, verifies each file once and fsyncs each file and the directory. Candidate qualification reads 57 payload files once (plus manifest), hashes and compiles those captured bytes, then reuses the AST map; static call-graph reads fall from 153 to 58 (95 fewer, 62.1%). Migration preflight compiles captured source bytes directly and avoids a further 56 staged-file rereads. These are I/O-count reductions, not measured wall-clock speedups. The runtime target installs admitted dependencies before copying the operator CLI and verifier, preserving the dependency layer across CLI-only changes; CI verifies this ordering. CI #411 measured 55,054,639 B runtime and 53,571,643 B maintenance on Linux/amd64; the +1 B / +48 B change from CI #400 is immaterial packaging metadata. Removing pip/ensurepip does not reduce image size because the pinned base layer remains and Docker records whiteouts. Runtime admission remains HOLD on the historical Compose source mismatch; no image was deployed and existing production services remain untouched.

## Compose service boundaries

| Service | Mounts and permissions |
|---|---|
| CLI | Image code; .state and full .secrets writable; server.env injected |
| Tunnel | Image code; .state writable; full .secrets read-only; server.env injected |
| Agent | Image code; .state writable; server.env injected; only .secrets/server read-only; no OpenAI key |
| Migrator | Source and deployment read-only; no network; no writable project mount or secret mount; temporary checks use tmpfs /tmp |
| Stager | Source and deployment read-only; only .migration writable; no network or secrets |

All services run non-root with a read-only root filesystem, dropped capabilities and no-new-privileges. There are no published ports, host networking, privileged containers, host-home mounts or Docker socket mounts. The tunnel health listener binds only to container loopback.

The current migration command is read-only preflight. It checks selector parity, pinned hashes, toolchain availability, syntax and Gitleaks without copying files or creating manifests. The container CLI no longer accepts `--source-root`; only the host launcher selects the source directory and bind-mounts it at `/source`, preventing an in-container caller from redirecting the read-only qualification path. The two-phase copy-only stager and exact MCP initialize/tools/list acceptance remain a hard prerequisite for any runtime import or tunnel start.

### Inactive staging boundary

The optional stager writes only a new `.migration/candidate-*` directory, excluded from Git and normal image builds. It runs with source read-only and network disabled; it never replaces `runtime/`. The selected server and dependency lock must match their pinned bytes. Candidate image build and offline discovery comparison are implemented; actual candidate qualification and promotion remain separate pending gates.

### Two explicit image targets

The Dockerfile is the executable source for build defaults; Compose describes runtime service boundaries only and never pulls the project image. `install` builds only the project-tagged runtime image. `install --maintenance` additionally builds a separate project-tagged maintenance image for offline migrator/stager and candidate qualification. Diagnostics, stdio and tunnel lifecycle reuse the runtime image; ordinary installs do not download or build maintenance tooling. Candidate build remains separate.

The runtime target copies the canonical runtime and its hash lock, then installs admitted dependencies before copying the operator CLI and verifier. CLI-only changes therefore preserve the expensive dependency layer in Docker's build cache. The migration target copies its own CLI/verifier inputs and does not install product runtime dependencies. CI enforces this ordering; it is a build-cache optimization, not a measured runtime-latency claim.

### Minimal build context

The default Docker context uses an explicit allowlist for the Dockerfile, Python sources and reviewed runtime lock/manifest/catalogue. Arbitrary project files, docs, tests, local state and non-code credentials are excluded by default. Extending the runtime beyond its flat Python module layout requires a reviewed allowlist change. The named candidate context is separate and must pass exact source inventory/digest checks before and inside the build. Code files themselves still require secret scanning; this is not a substitute for review.

### Native process and log lifecycle

The operator CLI execs the selected runtime or official tunnel-client instead of proxying its output or supervising a child. Compose init forwards signals and reaps children. Docker's service-local rotating `local` logger owns tunnel stdout/stderr; application-owned state and optional exported logs stay in the checkout. Do not copy Docker's internal log files or add a custom logger. Upstream: https://docs.docker.com/engine/logging/drivers/local/.

## First-principles findings and post-admission simplification (2026-12-04)

The repository is still a migration scaffold, not a friend-ready runtime: `runtime/` contains only its intentional placeholder and the canonical server has not been imported. Do not describe the current image build as a completed MCP installation.

A fresh inventory at docs head `2418635` finds 59 tracked files; no remaining tracked file is proven dead across source selection, build context, CI, docs, migration, candidate qualification and rollback. Relative to `main`, PR #2 removes 25 files: empty package/service/deploy/integration/ops scaffolds; the disconnected `mcp_lab_auth` and `mcp_lab_contracts` prototypes and their tests (superseded by the canonical runtime/SDK boundary in ADR 0007); the unused root `pyproject.toml` and `.python-version`; and the unused standalone stack-lock schema and Actions lock, whose checks now validate the actual manifests/workflows. The former standalone source-admission policy is consolidated into `docs/migration.md`; `runtime/README.md` is deliberately retained in Git and the runtime image as canonical runtime documentation, with CI asserting its presence. No further deletion is justified without a demonstrated lack of consumers or a source-admission review. `bin/mcp-lab` is 12,739 bytes and is more than a thin dispatcher: it scopes Compose to this checkout, protects against duplicate Tunnel IDs/processes, and exposes maintainer migration/candidate operations. The first two duties belong on the host; migration/candidate commands should leave the friend-facing command surface only after runtime admission and a CI replacement exist. The five Compose services and two image targets remain justified by distinct secret, network, privilege and lifecycle boundaries; do not merge them merely to reduce counts.

The reviewed Home Lab source has 38 ordered dynamic registrations and a 41/42-tool environment-dependent contract. Its `server.py` uses FastMCP private attributes (`_tool_manager` and `_mcp_server`) for grouped tools and guarded stdio, pinning the current source to MCP SDK 1.30.0 internals. A synthetic SDK 2.3.0 public-API grouped-facade probe now passes sync/async dispatch, original-schema validation, direct-call rejection, discovery and legacy stdio initialization, plus Streamable HTTP with the SDK's default localhost Host policy. Keep production on SDK 1.30.0 until the actual imported runtime, context behavior, structured outputs and complete 41/42-tool wire catalogue pass equivalent tests.

The source also contains host-specific addresses, absolute state paths and privileged helpers. These must become validated per-install configuration and explicitly enabled capability packs before friends can deploy the same repository safely. The complete module-by-module privilege and dependency audit remains open; see [tool capability inventory](tool-capability-inventory.md).

The runtime and maintenance images are already separated: the friend-facing runtime excludes Gitleaks and migration-only scripts, while the explicitly built maintenance image carries offline admission tooling. Keep that admission pipeline while source provenance and runtime parity remain blocked. After the imported runtime is accepted, reassess whether any maintenance command can move into CI rather than the maintenance image. Do not add another application runtime or service without a measured requirement.

Target remains a modular monolith: one canonical server, explicit capability packs and typed external configuration. Split a capability into another process/container only where the permission boundary or resource profile justifies it. Do not add a gateway, database, Redis or Kubernetes layer to the single-owner v1.
### Imported runtime host-capability compatibility gate

Do not import all 38 registrations into the default container profile unchanged. The source currently contains incompatible host-bound capabilities:

- The admin wrapper requires `sudo -n` and an external root-owned `/usr/local/libexec/homelab-admin` helper. That helper and its policy are not part of the runtime-only source selection, and the MCP Lab image has no `sudo` or host-helper mount.
- Host maintenance calls the Docker CLI and performs privileged container operations. The developer workflow module explicitly connects to `/var/run/docker.sock`. The MCP Lab image intentionally contains no Docker CLI and Compose intentionally does not mount the Docker socket.
- The developer workflow registrar eagerly imports stage 2, stage 3 and a scoped-router candidate, then reads owner-only qualification JSON from a fixed Home Lab root at module import. That evidence tree is absent from the selected runtime, so startup can fail before a tool is called. Load this pack only when explicitly enabled and move its project registry/evidence roots into validated per-install configuration.
- These modules cannot be made functional by simply copying their Python files. Do not weaken the core isolation by adding a general Docker socket mount or running the MCP server as root.

Introduce a capability manifest before import: each pack must declare its execution target (container or host), privilege level, required binaries, secrets, filesystem roots, network access, optional dependencies, import-time evidence/configuration, enablement default and invocation tests. Load optional registrars lazily; importing the core server must not read owner-only project state or qualification files. Keep the portable unprivileged packs in the canonical container. Keep router/admin/Docker/developer operations disabled by default until a narrow host-side helper or a separately reviewed host integration exists. The installer should explain which packs are unavailable and why, rather than advertising tools that cannot execute.

The current admin wrapper also allows a 1-GiB JSON payload before invoking a helper whose input limit is 280 KiB; align these limits and bound output before exposing the pack. The FD-pinned helper candidate improves path safety but has a 1-GiB read limit and is not qualified. Review its actual resource need and run its regression suite before adopting it.