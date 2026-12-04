# Docker-first deployment

## Status

The canonical CI/security status, verified test evidence and remaining release gates are maintained in the [roadmap](roadmap.md). Runtime import and production cutover remain blocked until source provenance, dependency reproducibility, capability portability and full MCP parity are independently qualified.

The universal product dependency lock is committed and CI-qualified. The migration image reads the 29-pin application input and hash lock from a separate /workspace/lock-input directory, verifies that the application pins match the 30-entry deployed source freeze after excluding installer-only pip==24.0, and stages only requirements.lock inside the candidate runtime inventory. CI regenerates and byte-compares the lock, then verifies binary-only wheel availability on Linux amd64 and arm64. The runtime image defers dependency installation until canonical runtime/server.py is admitted. This closes dependency-lock reproducibility, not the independent source/deployed Compose provenance gate.

The artifact-download stages remain independent: the default runtime downloads only the pinned tunnel-client, while the maintenance image downloads only Gitleaks. Both use a small Python-standard-library fetcher that streams HTTPS, verifies the architecture-specific SHA-256 before reading the archive, and copies exactly one regular-file member without extracting archive paths. The Docker build no longer installs curl or a separate archive utility. The fetcher exists only in intermediate stages; final images retain the same artifact separation. The host launcher creates project-local state, so no state-directory/chown layer is baked into the common image.

The image has not yet been installed on the test server. A read-only Docker inventory showed existing host containers; none were changed and no MCP Lab service was started. Runtime import, tunnel start and production cutover remain blocked.

## Friend-ready first-run target

The final user journey is clone, enter the project folder and run one guided command:

~~~sh
git clone https://github.com/Joka-kun/mcp-lab.git
cd mcp-lab
./bin/mcp-lab install --interactive
~~~

This command is a target, not current behavior. Today, `./bin/mcp-lab install` only builds the pinned image. The guided flow must not be declared ready until it creates local config/secrets, optionally configures the operator's own tunnel, starts the Compose project, verifies MCP discovery and prints client instructions.

Every installation uses its operator's own credentials. The OpenAI tunnel is optional; local agents must work without the Runtime API Key. See [product vision](product-vision.md).



## Host prerequisites

- Docker Engine.
- Docker Compose plugin v2.
- A normal non-root user with permission to access Docker.

The launcher refuses to run as root and never retries through sudo. It does not need host Python, uv, Gitleaks or tunnel-client. If Docker access is unavailable, fix the user's normal Docker permissions rather than running MCP Lab with sudo.

## Project-local layout

The launcher derives the checkout root from its own location, creates local state directories and derives a unique Compose project name from the resolved project path. The image tag is also project-scoped, so two checkouts do not overwrite each other's local image tag.

| Project path | Purpose |
|---|---|
| `.state/config.json` | Tunnel ID reference and canonical server argv; mode 0600 |
| `.state/home/` | Container HOME |
| `.state/config/`, `.state/data/`, `.state/state/` | XDG configuration and application state |
| `.state/logs/` | Application logs and optional operator exports; no duplicate tunnel-client log |
| `.secrets/runtime-api-key` | OpenAI Runtime API Key; file mode 0600, available only to CLI and tunnel containers |
| `.secrets/server.env` | Server-only environment variables; file mode 0600, injected into CLI/tunnel/agent containers |
| `.secrets/server/` | Server-only file credentials; directory mode 0700, mounted read-only into tunnel and agent containers |

All paths are relative to the selected checkout. No `/root`, host HOME, host `~/.config`, host virtual environment or host systemd unit is used.

## Compose service boundaries

| Service | Writable project mounts | Read-only mounts / restrictions |
|---|---|---|
| `cli` | `.state`, `.secrets` | Image code read-only; non-root; no Docker socket |
| `tunnel` | `.state` | Image code read-only; `.secrets` read-only; no published health/MCP port |
| `agent` | `.state` | Image code read-only; `server.env` injected and `.secrets/server/` read-only; no OpenAI Runtime API Key; stdio only |
| `migrator` / `stager` | Only the stager writes inactive `.migration/` | Separate maintainer image; source and deployed runtime read-only; no network or secrets; root filesystem read-only; temporary checks use tmpfs `/tmp` |

`install` builds only the project-tagged runtime image. Maintainers explicitly use `install --maintenance` to build a separate migration image containing Gitleaks and migration/candidate tooling. Normal operator installs do not download or ship these maintenance-only tools. Compose uses installed images with `pull_policy: never`; normal commands do not build or pull them. A candidate is built separately.

Every service uses a read-only root filesystem, dropped Linux capabilities and `no-new-privileges`. There are no published ports, host networking, privileged containers, host-home mounts or Docker socket mounts. The internal tunnel health listener binds only to container loopback.

The host wrapper checks Compose labels and scans visible host process arguments before starting/restarting a Tunnel ID. If an external container or legacy host process has the same or an unprovable Tunnel ID, startup is refused. It never kills or stops a process owned by another project.

## Commands

~~~sh
# Build the small runtime image; no containers are started.
./bin/mcp-lab install

# Maintainers only: also build the separate offline migration image.
./bin/mcp-lab install --maintenance

# Read current project-local status.
./bin/mcp-lab status

# Run source parity, toolchain, syntax and Gitleaks checks in the read-only migrator.
./bin/mcp-lab migrate-runtime --check --source-root /absolute/path/to/selected/source --deployed-root /absolute/path/to/deployed/runtime
~~~

Both source and deployed runtime paths must be absolute existing directories. The host wrapper resolves both, then the offline migrator mounts both read-only with no writable project mount.

After the two-phase runtime migration and exact MCP acceptance pass, the remaining operator commands will be:

~~~sh
./bin/mcp-lab setup --tunnel-id tunnel_...
./bin/mcp-lab tunnel doctor
./bin/mcp-lab tunnel start
./bin/mcp-lab tunnel status
./bin/mcp-lab tunnel logs
~~~

These tunnel commands are implemented but must not be used until the canonical runtime has been imported and accepted. `setup` stores the API key in the project-local secret mount; the long-running tunnel service sees that mount read-only.

## Image qualification

- Python 3.12.16 slim Bookworm is pinned by a multi-architecture manifest digest as a candidate. The production runtime remains on Python 3.12.3 until imported-runtime acceptance.
- Official OpenAI tunnel-client v0.0.20 release archives are pinned by SHA-256 for amd64 and arm64.
- Gitleaks 8.30.1 release archives are pinned by SHA-256 for amd64 and arm64. The maintenance and candidate-build stages use the pinned scanner; the default runtime and final candidate image do not ship it.
- CI currently builds and smoke-tests linux/amd64. An arm64 build remains a separate qualification gate.
- Runtime dependencies are installed and checked during image build from `runtime/requirements.lock` once the approved migration stage creates that file. The final runtime, maintenance and candidate images all remove `pip` and `ensurepip`; only the intermediate `migration-build`/candidate build steps retain pip for qualification. The final maintenance image retains Gitleaks for source scans, while the final candidate removes Gitleaks after scanning and dependency installation. No host or final-image package-manager operation is part of deployment.

## Current hold points

1. Build the image on the test server without starting a service; compare the runtime UID and project-local paths.
2. Complete the separate two-phase copy-only migration and exact 41/42-tool MCP acceptance.
3. Verify local and SSH stdio agent handshakes.
4. Only then perform a separately approved tunnel cutover with a rollback plan.

The current branch has not changed the existing runtime source, production tunnel, router, firewall or existing Docker projects.

Build context is default-deny: only explicitly admitted application/runtime inputs enter the normal Docker context. Do not keep credentials in admitted Python or lock files. CI checks synthetic excluded files and rejection of an unadmitted named candidate context.

Tunnel and local stdio processes replace the Python dispatcher with `exec`, preserving the existing Compose init boundary and avoiding a custom stdout relay. Tunnel output uses Docker's native local driver with 10m × 3 rotation. Engine-managed logs are not part of project-local application state or backup. No Docker daemon configuration is changed.

The offline `migrator` and `stager` use a separate project-tagged maintenance image and share one Compose definition and the same two read-only source mounts. The stager alone adds the writable inactive `.migration` directory; neither job receives server or tunnel credentials. CI verifies the resolved native Compose JSON model, including exact mount targets, read-only flags and network isolation, rather than relying solely on source text.

The common stage no longer explicitly requests Bash as an additional OS package; the pinned Python base image may already include it. Dockerfile build steps use the base image's POSIX `/bin/sh`, and runtime commands invoke Python or pinned native binaries directly. The host `bin/mcp-lab` launcher is independently POSIX sh.

## Shared OS base

A single pinned Python base stage installs CA certificates once. Independent build-only artifact stages invoke `fetch_pinned_artifact.py`, which streams official HTTPS archives, verifies SHA-256 before archive inspection, and copies only the requested regular executable member to `/out` without path extraction. No curl, tar or unzip package is installed. The helper is copied only into intermediate download stages; the default runtime contains only `verify_runtime.py` from the scripts directory. The final maintenance image contains the migration selector, candidate qualifier and Gitleaks but no pip/ensurepip. The final candidate retains the verification scripts and admitted runtime dependencies, but removes pip/ensurepip and Gitleaks before it is used for offline MCP discovery. Project state directories are created by the host launcher and bind-mounted, not baked into the image.

The host launcher handles `./bin/mcp-lab --help` (and no arguments) before checking Docker or creating `.state`/`.secrets`. First-run discovery is therefore available before the image is built. Operational commands still require Docker Engine and Compose v2.
