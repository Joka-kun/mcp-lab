# MCP Lab

One canonical MCP server, the official OpenAI tunnel-client, a small operator CLI, and standard MCP access for local agents — deployed from one project folder with Docker Compose.

## Current status

The Docker-first migration scaffold is implemented on branch `feat/lean-runtime-migration`, PR #2 (Draft/open). It is not yet a friend-ready MCP installation: the canonical runtime has not been imported, and full 41/42-tool acceptance and guided onboarding remain release gates. The Docker image has been built in CI, not installed on the test server. Canonical CI evidence and release gates live in the [roadmap](docs/roadmap.md).

The images pin a Python 3.12.16 base candidate by digest, official tunnel-client v0.0.20 and Gitleaks 8.30.1 by per-architecture SHA-256. The default runtime downloads only tunnel-client and excludes Gitleaks/migration scripts; the separate maintenance image downloads Gitleaks and excludes tunnel-client. The committed universal dependency lock is regenerated and compared in CI; binary-only wheel coverage is verified on Linux amd64 and arm64. Runtime dependencies install only when the canonical server.py is admitted, so the current placeholder image remains lean. Production remains on Python 3.12.3 until the imported runtime passes the exact 41/42-tool acceptance contract. The Docker image build currently qualifies linux/amd64; the arm64 image build remains pending.

## Independent self-hosted installs

MCP Lab is intended for independent operators: the owner and friends each clone the repository onto their own server, use their own project directory and credentials, and run their own Compose instance. No installation depends on the developer's private infrastructure, IP, hostname, SSH keys, Tunnel ID or API keys.

The target guided first-run command is `./bin/mcp-lab install --interactive`; it is not implemented yet. Today, `./bin/mcp-lab install` builds the runtime image only; maintainers can additionally run `./bin/mcp-lab install --maintenance` to build the separate offline migration image. Ordinary commands never implicitly build or pull either image. The runtime import, full tool acceptance and guided onboarding remain release gates.

See [product vision](docs/product-vision.md) and [ready-made component review](docs/research/ready-made-components.md).

See [ADR 0006](docs/adr/0006-project-local-docker-deployment.md), [ADR 0007](docs/adr/0007-canonical-runtime-owns-tool-contracts.md), [deployment](docs/deployment.md), [migration](docs/migration.md) and the [roadmap](docs/roadmap.md).

## Architecture

~~~text
Selected project folder
├── bin/mcp-lab             shell-only Docker Compose dispatcher
├── Dockerfile              pinned runtime + isolated maintenance image
├── compose.yaml             project-scoped cli/tunnel/agent/migrator/stager jobs
├── .state/                  config, HOME/XDG data and logs
├── .secrets/                Runtime API Key + server-only env/file secrets
├── .migration/              inactive source candidates (ignored by Git/build)
├── apps/control-plane/      small operator CLI
├── runtime/                 future imported canonical MCP runtime
└── docs/                    architecture, ADR, deployment and roadmap
~~~

- The host launcher resolves its own checkout root and invokes Docker Compose with a deterministic project identity derived from that root.
- Each checkout gets its own Compose project and image tag; there are no fixed container names or global Compose operations.
- The host launcher refuses root/sudo execution. It does not run host Python, MCP server or tunnel-client.
- All application processes run in containers. Containers use a non-root UID, read-only root filesystem, dropped capabilities and no-new-privileges.
- No Docker socket, host network, privileged mode, host-home mount or published MCP port.
- The one-shot CLI service has write access to `.secrets`; the tunnel service mounts it read-only. Local agents receive only `.secrets/server.env` and `.secrets/server/`, never the OpenAI Runtime API Key.
- Tunnel stdout/stderr use Docker's local rotating log driver (10 MB × 3 files); access through scoped Compose logs. Application-owned state remains in the project folder. Export logs explicitly into `.state/logs/` if needed; Docker's internal log storage is engine-managed.
- The migrator preflight mounts the source read-only and has no writable project mount; temporary syntax and Gitleaks checks use container `/tmp`.

## Safe commands available now

Run these from any working directory; the launcher resolves the repository path itself.

~~~sh
# Show commands before Docker or image setup is required.
./bin/mcp-lab --help

# Build the small runtime image only; does not start a service.
./bin/mcp-lab install

# Maintainers only: also build the separate offline migration image.
./bin/mcp-lab install --maintenance

# Inspect the project-local deployment/configuration state.
./bin/mcp-lab status

# Read-only source qualification in the migrator container.
./bin/mcp-lab migrate-runtime --check --source-root /absolute/path/to/selected/source --deployed-root /absolute/path/to/deployed/runtime
~~~

The migration command is maintainer-only and is not needed by friends or normal operators. Both source and deployed runtime roots must be absolute existing directories. The migrator mounts both read-only and has no network. It compares actual deployed Python bytes and deployment manifest with the selected source, without executing the legacy deployment script. The check validates selector parity, pinned source hashes, toolchain availability, Python syntax and Gitleaks in a temporary directory. It does not copy files, install dependencies, create a host or project `.venv`, write manifests, publish Git commits or change services.

An explicit `--stage` option copies the qualified snapshot into a new inactive `.migration/candidate-*` directory. Both modes require a previously built image and do not request a rebuild. The live source has not yet been qualified in the new stager.

Do not run `setup`, `tunnel start` or local-agent registration until the two-phase runtime migration and exact MCP acceptance gates are complete. See [migration status](docs/migration.md).

## Runtime and local agents

The official tunnel-client owns tunnel authentication, polling, response delivery and ChatGPT transport. It launches the canonical MCP server over stdio. Local agents use the same server through standard MCP stdio; remote agents use SSH stdio. No second tool registry or custom gateway is required.

The product hash lock is committed and CI-qualified. The runtime image carries the lock but installs application dependencies only when canonical server.py is admitted. After installation and `pip check`, the final runtime image removes `pip` and `ensurepip`. The final maintenance image also removes `pip`/`ensurepip` but retains Gitleaks for source admission; the final candidate removes `pip`/`ensurepip` and Gitleaks after source scanning, hash-locked installation and `pip check`. Only the intermediate `migration-build`/candidate build steps retain package tooling. The maintenance image reads lock inputs from `/workspace/lock-input`; the stager verifies source-freeze parity and the product-lock digest, then places only `requirements.lock` in the candidate runtime inventory. Replacing the canonical server remains a configuration change; it must not change the Tunnel ID, Runtime API Key reference or ChatGPT connector.

## Project records

- [Architecture](docs/architecture.md)
- [ADR 0006 — project-local Docker deployment](docs/adr/0006-project-local-docker-deployment.md)
- [Deployment](docs/deployment.md)
- [Runtime migration](docs/migration.md)
- [Preliminary tool capability inventory](docs/tool-capability-inventory.md)
- [Tunnel setup](docs/tunnel-setup.md)
- [Secrets model](docs/secrets.md)
- [Local agents](docs/local-agents.md)
- [Recovery and rollback](docs/recovery-and-rollback.md)
- [Versioning](docs/versioning.md)
- [Roadmap](docs/roadmap.md)
- [Pinned stack manifest](versions/stack.lock.json)

Candidate build and discovery verification: see [migration](docs/migration.md). Neither command promotes the candidate.
