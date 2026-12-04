# MCP Lab — Product Vision

## The product we are building

MCP Lab is a complete, portable, self-hosted MCP environment that an individual can deploy on their own server and operate without the developer's help.

The owner must be able to replace the current MCP runtime with MCP Lab. After that, a friend should be able to receive the repository link, clone it onto their own Linux server or server, run one guided installation command, enter their own credentials and get an independent working instance.

This is not a shared hosted MCP and not a copy of the developer's private infrastructure. Each installation belongs to its operator.

## Primary user journey

Target experience after the installer is completed:

~~~bash
git clone https://github.com/Joka-kun/mcp-lab.git
cd mcp-lab
./bin/mcp-lab install --interactive
~~~

The interactive install command is a target, not the current behavior. Today, the Docker-first branch's install command builds the pinned image; runtime import, tunnel setup and acceptance remain gated.

The final installer should:

1. Check Linux distribution, CPU architecture, Docker Engine/Compose, disk space, file permissions and required ports.
2. Explain any missing prerequisite and ask before making host-level changes.
3. Create project-local state and secrets with restrictive permissions.
4. Ask for the operator's own Tunnel ID and Runtime API Key if they want ChatGPT connectivity. The tunnel is optional.
5. Allow a local-only setup for users who connect through MCP stdio without ChatGPT.
6. Build or pull pinned artifacts, run official tunnel-client doctor when configured, start only this checkout's Compose project and wait for health checks.
7. Perform a real MCP initialize/tools/list check and show exact connection instructions for ChatGPT and local agents.
8. Print a short status and recovery guide.

The installer must never ask for or reuse the developer's credentials.

## Architecture selected for v1

The current lean implementation branch has selected a small, direct architecture:

- One canonical MCP server owns tools, schemas and application logic.
- The official OpenAI tunnel-client owns tunnel authentication, polling, response delivery and ChatGPT connector transport.
- A thin project-local CLI owns setup, config validation, diagnostics, server selection and lifecycle.
- Docker Compose owns the application process boundary and deployment lifecycle.
- Local agents connect directly to the same canonical MCP server over standard stdio.
- Remote local agents can use SSH stdio to launch the same project-local Compose job.
- The custom MCP gateway prototype is retained as research only, not as a v1 runtime dependency.

The default topology must remain minimal. Do not add a second gateway, agent daemon, database, Redis, message broker, UI or service mesh without a concrete requirement and measured benefit.

## Transports

**Stdio is the v1 default.** It is sufficient for the OpenAI tunnel-client and local/SSH agent clients, avoids a listening port and keeps deployment simple.

The current production baseline also has a loopback-only Streamable HTTP gateway. Before removing that transport from the replacement, inventory its actual consumers. If a required consumer exists, retain HTTP as an optional, authenticated, loopback-only adapter over the same canonical server; do not duplicate tool logic or add a public listener by default.

## Full tool capability

The current runtime baseline records 38 registrar entries and an accepted live surface of 42 tools with the artifact environment configured, or 41 without that optional artifact configuration. These counts are compatibility facts; they are not proof that the tools have been imported into MCP Lab.

The full MCP Lab profile must preserve the supported tool surface and stable tool contracts. See the [preliminary capability inventory](tool-capability-inventory.md) for the current pack and portability map. For every tool, record:

- name, description and input schema;
- required capability and default permission;
- dependencies, environment variables and credentials;
- read/write/privileged behavior;
- timeout, output limit and cancellation semantics;
- health/readiness state;
- deterministic error when a prerequisite is missing.

Tools requiring external accounts must use credentials supplied by the operator. Tools requiring host administration must use a reviewed, narrowly scoped helper or an explicitly documented capability boundary. No unrestricted shell, root container or Docker socket is allowed by default.

## Portable deployment

- Docker Engine and Compose v2 are the initial host prerequisites.
- All application processes run in containers; the host launcher is shell-only.
- The operator can place the checkout in any project directory.
- Config, HOME/XDG data, state, logs and secrets are project-local by default.
- Each checkout gets its own Compose project identity and image tag.
- Containers run non-root, with read-only filesystems where practical, dropped capabilities and no-new-privileges.
- No host-home mount, host network, privileged mode, published MCP port or Docker socket mount by default.
- The OpenAI Runtime API Key is isolated from local-agent jobs. Server-only credentials are separate.
- Images and downloaded binaries are pinned by digest/SHA-256.

Initial CI qualification currently covers linux/amd64. Arm64 checksums are recorded, but an arm64 image build remains a separate qualification gate.

## Capability packs

The full supported tool set should be preserved, but not every pack is universally configured. The current source contains personal infrastructure and domain-specific integrations; those must not inherit the developer's endpoints or credentials.

Provisional pack boundaries from the first source review:

- **Core operations:** safe health, project-local files, Git and Compose workflows after their path/permission contracts are generalized.
- **Infrastructure:** host, Docker, SSH, VPS, router and VPN operations; requires operator-defined targets and, where needed, a narrowly scoped host helper.
- **Artifacts and projects:** artifact intake, project identities, file references and reservations; requires the operator's own project registry and storage root.
- **Domain integrations:** project workflow, audio/NPU, hardware and LLM-specific workflows; optional packs with explicit software, path and credential prerequisites.
- **Developer workflow:** Beads, OpenSpec, Codebase Memory, GitHub and related tooling; enabled only when the operator chooses to install/configure those dependencies.

These are provisional categories, not a final tool-to-pack mapping. The complete mapping must be produced from the exact admitted source and tested against the 41/42-tool catalogue.

A full profile may include all supported packs, but each tool must show READY, NEEDS_CONFIG, NEEDS_CREDENTIALS, NEEDS_HOST_HELPER or UNSUPPORTED with a concrete reason. No tool may silently target the developer's server, desktop, router, project path or account.
 
### Privileged capability packs

Some current tools rely on root-owned helpers, sudo, TPM inventory or a host script runner with Docker access. These capabilities are not part of the default core. They may be offered as an optional host-operations pack only after a minimal host helper is designed, reviewed and tested. The helper must expose fixed named operations with validated arguments, not arbitrary shell or arbitrary script execution. If a capability cannot be safely generalized for another operator's server, keep it disabled rather than weakening the container boundary.

## Operator experience

The finished CLI should provide one guided install and simple day-to-day operations:

- install / setup;
- status / doctor;
- tunnel start / stop / restart / logs (only when the tunnel is configured);
- agent config;
- server verify / replace;
- update / backup / restore / rollback;
- down without deleting user data.

Diagnostics should be read-only. Updates and destructive operations must be explicit, scoped to this checkout and reversible.

## Definition of friend-ready

A person with a clean supported server and their own credentials can:

1. Clone the repository and complete the guided install without developer-specific instructions.
2. Start and restart the system reliably.
3. Connect ChatGPT through their own tunnel, or connect a local agent without the tunnel.
4. See which tools are ready and exactly which credentials/dependencies are missing.
5. Run the full supported tool profile without silent feature loss.
6. Update, back up, restore and roll back using documented commands.
7. Recover from a failed update without losing configuration or data.

This must be tested on a second independent server/account, not inferred from the developer's server.

## What MCP Lab is not

MCP Lab is not a generic VPS/PaaS control panel, a new container orchestrator, a multi-tenant hosted service or a second MCP gateway layered in front of the official tunnel-client. Its value is a coherent, well-tested tool environment and a simple self-hosted operator experience.
