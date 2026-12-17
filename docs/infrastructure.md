# Infrastructure targets and the host helper

MCP Lab operates only on infrastructure targets an operator has explicitly
registered. A target records its provider, canonical endpoint, a pinned SSH host
key fingerprint and a non-secret credential reference; the secret key material
lives in owner-only files under the state directory and is never copied to
SQLite, logs or tool results. Read the target catalogue with `mcp-lab infra
targets` or the `infrastructure_targets` MCP tool.

Operations run through a provider adapter resolved per target. An explicitly
registered adapter takes precedence; otherwise MCP Lab builds a default — the
shared bounded process runner for a local target, the OpenSSH transport for an
SSH target, and the local Docker engine for Compose projects. Providers without
an implemented executor (Linux, network) fail closed until their slice lands,
so an operation never runs against a guessed command.

## The non-resident host helper

Remote Linux targets execute operations through a small bundled executable, the
host helper (`mcp_lab.infrastructure_host_helper`). It is an ordinary program,
not a resident service: OpenSSH runs it as the forced command for the target's
dedicated key. For every operation the Core sends exactly one versioned JSON
request over stdin; the helper validates the protocol version, the operation ID
and the typed arguments, selects the fixed executable/argv for that operation,
runs it under the shared bounded process runner and writes one versioned JSON
response to stdout. It rejects a PTY, any forwarding and any extra command text
(including `SSH_ORIGINAL_COMMAND`). The helper imports only the Python standard
library plus the `mcp_lab` package, so a remote host needs `python3` and the
package — nothing else.

## Provisioning a remote target

1. Generate a dedicated key pair for the target and keep the private key in the
   owner-only credentials directory; never reuse an interactive login key.

   ```sh
   ssh-keygen -t ed25519 -N "" -f <credentials-dir>/<credential-ref>.key
   ```

2. Install the host helper on the remote host so the operator account can run
   it. A wrapper that points at the packaged module is enough:

   ```sh
   #!/bin/sh
   exec /usr/bin/python3 -m mcp_lab.infrastructure_host_helper
   ```

   with `PYTHONPATH` set to the directory that contains the `mcp_lab` package.

3. Append a forced-command entry to the remote account's `authorized_keys`. The
   options remove the PTY, disable forwarding and restrict the key:

   ```
   command="/path/to/mcp-lab-executor",no-pty,no-port-forwarding,no-agent-forwarding,no-X11-forwarding,restrict ssh-ed25519 AAAA... <credential-ref>
   ```

4. Pin the server host key. Record the public key in an owner-only
   `known_hosts` file next to the identity and store its SHA-256 fingerprint as
   the target's `host_key_sha256`:

   ```sh
   ssh-keyscan -t ed25519 <host> >> <credentials-dir>/<credential-ref>.known_hosts
   ssh-keygen -lf <credentials-dir>/<credential-ref>.known_hosts
   ```

5. Register the target in MCP Lab with its endpoint, fingerprint and credential
   reference, then grant it the operations it may run:

   ```sh
   mcp-lab infra ... # register via the CLI or the infrastructure MCP tools
   ```

The transport then connects with `StrictHostKeyChecking=yes`, the pinned
`UserKnownHostsFile`, `IdentitiesOnly=yes`, `-T` and `ClearAllForwardings=yes`.
A server that presents a different key stops the connection before execution and
is reported as a host identity error.

## Verifying the installation

From the Core host, confirm the restricted path end to end:

```sh
# A valid request returns one versioned JSON response.
printf '{"protocol":1,"operation":"docker.inventory","arguments":{}}' |
  ssh -T -i <credentials-dir>/<credential-ref>.key \
      -o UserKnownHostsFile=<credentials-dir>/<credential-ref>.known_hosts \
      -o StrictHostKeyChecking=yes -o ClearAllForwardings=yes \
      <user>@<host>

# Extra command text is rejected; the helper reads stdin only.
ssh -i <key> <user>@<host> 'rm -rf /'   # forced command ignores this text
```

A wrong or rotated server key must fail with a host identity error rather than
falling back to interactive acceptance.

## Rotating keys

Rotate the target identity key by generating a replacement, installing its
public key in the forced-command `authorized_keys` entry, replacing the
owner-only private key file, and re-registering the target's credential
reference if it changed. The old key can be removed from `authorized_keys` once
the new one is confirmed.

Rotate the pinned host key by re-running `ssh-keyscan` into a new
`known_hosts` file, updating the target's `host_key_sha256` fingerprint and
replacing the old file. Until the fingerprint is updated, a host key change
stops execution, so update both together during a maintenance window. Pending
plans that were confirmed against the old target identity are invalidated and
must be planned again.

Secret bytes never enter SQLite, logs or tool results; only references,
fingerprints and bounded operation evidence are stored.

## Docker adapter fields and limits

The Docker provider adapter (`mcp_lab.infrastructure_docker`) runs the pinned
Docker operation catalogue through a base executor and returns bounded typed
records. No labels, secrets or environment values are ever returned. Every list
is capped and every field is length- and control-character-checked; a response
with an unexpected column count or an over-long field fails closed.

| Operation | Returned fields | Cap |
| --- | --- | --- |
| `docker.inventory` | `containers[]` of `{id (12), image, name, state, status, ports}`, `container_count` | 512 containers |
| `docker.images.list` | `images[]` of `{id (12), repository, tag, size}`, `image_count` | 256 images |
| `docker.networks.list` | `networks[]` of `{id (12), name, driver, scope, ipv6}`, `network_count` | 256 networks |
| `docker.volumes.list` | `volumes[]` of `{name, driver, scope}`, `volume_count` | 256 volumes |
| `docker.container.inspect` | `inspect` of `{id, image, name, state, restart_count}` | single record |
| `docker.container.stats` | `stats` of `{id (12), cpu_percent, mem_usage, mem_percent, net_io, block_io}` | single record |
| `docker.container.logs` | `logs` text | 64 KiB |
| `docker.privilege` | `privilege` of `{server_version, operating_system, architecture, docker_root_dir, cgroup_driver, cgroup_version, rootless}` | single record |
| lifecycle (start/stop/restart/pause/unpause/remove, image pull/rm, network/volume rm) | `{operation_id, ok}` | — |

Field limits: identifiers 128 characters (containers, images, networks and
stats are shortened to a 12-character id), names/images/status/ports up to 256,
ports up to 512, state/driver up to 64, scope up to 32, ipv6 up to 8. The
adapter is registered as the `docker` provider adapter and resolves a local
fixed-argv executor or a remote OpenSSH executor per target.

`docker.privilege` reports the daemon's own facts so an operator can verify a
target's `privilege_level`. The `rootless` flag is a documented heuristic: a
rootless daemon keeps its data directory under the user's home, while a rootful
daemon uses the `/var/lib/docker` default. Rootless targets are preferred; a
rootful target is labelled `host-admin-equivalent`, and its state-changing
grants require an explicit `rootful_accepted` target-policy acceptance before
they can be registered or executed. Read-only operations such as
`docker.privilege` and `docker.inventory` run on a rootful target without that
acceptance.

## Bundled image clients

The single primary image bundles the minimum clients needed for configured
infrastructure targets: a pinned Docker CLI and the OpenSSH client, plus `git`.
The Docker CLI is the official static client binary, pinned by version and a
per-architecture SHA-256 digest that the build verifies before extracting only
the `docker` executable; the raw Docker daemon socket is never mounted and there
is no separate Compose profile. A passwd entry for the runtime uid lets the
bundled OpenSSH client resolve its user under the non-root runtime account.

| Client | Version | Pinned digest |
| --- | --- | --- |
| Docker CLI (linux/amd64) | 28.5.2 | `ea90cfd12e1eeb12aa1c971741adb8bd4ed88e2a574eaac13f5029a1dbc6300d` |
| Docker CLI (linux/arm64) | 28.5.2 | `9e4f82996ab790724094475ebed33a736434bfe5d45231b676fef22ffb80044d` |
| OpenSSH client | Debian bookworm package | signed apt repository |

The image is verified by `scripts/ci/accept_clean_room.sh`: it builds, checks
the architecture, then runs the image offline (`--network=none`), read-only with
all capabilities dropped and no-new-privileges, against fresh state. The
acceptance asserts a ready Core, healthy bundled components and the canonical
MCP tool surface over stdio. A clean offline start and the bundled `docker`
and `ssh` clients were confirmed on linux/amd64; the final image measures about
1.1 GiB including the Python environment and the three native components.

## Compose adapter

The Compose adapter operates on explicitly registered Compose projects. It
builds a fixed `docker compose -f <file> ...` argv for the named operation and
runs it under the shared bounded process runner with the project's canonical
root as the working directory. Caller input never becomes a shell command, and
the file set is always the validated one from registration; a multi-file
project passes each registered file as its own `-f` flag in registration order.

| Operation | Risk | Effect |
| --- | --- | --- |
| `compose.config` | read-only | bounded effective-configuration preview |
| `compose.ps` | read-only | per-service state and health records |
| `compose.up` | change | create and start the project (`up -d`) |
| `compose.restart` | change | restart services |
| `compose.stop` | change | stop services |
| `compose.pull` | change | refresh images |
| `compose.down` | destructive | stop and remove containers and networks |

The destructive `compose.down` consumes the one-time confirmation bound to the
exact target and arguments, like every destructive operation. Recoverable
rollback: `ComposeAdapter.snapshot` captures the bounded effective configuration
as a recovery artifact that can be recorded on a plan's recovery path, and a
`compose.down` is recoverable by running `compose.up` again (named volumes
survive `down` unless explicitly removed). The supported Compose feature set is
the standard v2 command surface (config, ps, up, down, restart, stop, pull)
over registered file sets; arbitrary Compose file paths are rejected because
only registered projects resolve.

## Linux host observations

The Linux adapter runs named read-only observations on a registered Linux host —
a local target through the shared bounded process runner, or a remote target
through the OpenSSH forced-command host helper. Caller input never becomes a
shell command; every observation is fixed argv.

| Operation | Command | Returned fields |
| --- | --- | --- |
| `linux.host` | `uname -a` | `host.uname` |
| `linux.processes` | `ps -eo pid,ppid,user,pcpu,pmem,etime,comm` | `processes[]` of `{pid, ppid, user, cpu_percent, mem_percent, elapsed, command}`, `process_count` |
| `linux.services` | `systemctl list-units --type=service` | `services[]` of `{unit, load, active, sub_state, description}`, `service_count` |
| `linux.journal` | `journalctl -o short` | `journal[]` lines, `entry_count` |
| `linux.filesystem` | `df -hTP` | `filesystems[]` of `{device, size, used, available, use_percent, mount}`, `filesystem_count` |

List observations honour a `limit` argument (1-1000, default 100) for
pagination. Every field is length- and control-character-checked. Process
listings use the command name rather than full arguments, so secrets passed in
argv are not exposed. All of these operations are read-only and need no
confirmation; named service changes are a separate, separately authorized slice.

## Named service changes

The Linux adapter also exposes named systemd service changes. Every unit name
is validated against a strict unit-name allowlist (a systemd unit name ending
in `.service`, `.timer`, `.socket`, `.target`, `.path`, `.mount` or `.slice`),
so caller input can never become a shell command or escape the operation
surface.

| Operation | Risk | Command |
| --- | --- | --- |
| `linux.service.status` | read-only | `systemctl show <unit>` (bounded ActiveState/SubState/UnitFileState) |
| `linux.service.start` | change | `systemctl start <unit>` |
| `linux.service.stop` | change | `systemctl stop <unit>` |
| `linux.service.restart` | change | `systemctl restart <unit>` |
| `linux.service.enable` | change | `systemctl enable <unit>` |
| `linux.service.disable` | change | `systemctl disable <unit>` |

Service changes run under the same risk policy as every other operation: they
must be granted to the target, pass policy evaluation at plan and execution
time, and are audited through the append-only event stream. Each change
declares a recovery behaviour: reconciliation observes the unit's real state
(`ActiveState`/`UnitFileState`) and reports `effect_observed`, so a restarted
control plane completes a plan whose effect already landed instead of
replaying it. A host that grants service changes through a non-interactive
privilege broker (for example passwordless `sudo`) configures it as a fixed
argv prefix on the adapter; no caller input joins it.

## Network diagnostics and route changes

The network adapter exposes bounded, named checks for registered targets.
Every operation is fixed argv; caller input never becomes a shell command,
and a connectivity check probes exactly one named address — never a range,
never a list — so diagnostics cannot turn into host scanning.

| Operation | Risk | Command | Returned fields |
| --- | --- | --- | --- |
| `network.interfaces` | read-only | `ip -o addr show` | `interfaces[]` of `{index, name, family, address}`, `interface_count` |
| `network.routes` | read-only | `ip -o route show` | `routes[]` of `{destination, via, device}`, `route_count` |
| `network.dns` | read-only | `cat /etc/resolv.conf` | `nameservers[]`, `search_domains[]`, `nameserver_count` |
| `network.connectivity` | read-only | `ping -c 1 -W 3 <address>` | `reachable`, `address` |
| `network.route.show` | read-only | `ip -o route show <destination>` | `routes[]`, `route_count` |
| `network.route.add` | critical | `ip route add <destination> via <gateway> [dev <device>]` | `ok`, `rolled_back`, `destination` |
| `network.route.del` | change | `ip route del <destination>` | `ok` |

Addresses are validated as a single literal IPv4/IPv6 address or hostname;
CIDR ranges, comma-separated lists, globs and shell metacharacters are
rejected. Destinations for route operations are IPv4 CIDR prefixes.

`network.route.add` is the only named configuration change. It is
critical-class, so the pipeline requires an explicit recorded recovery plan
before execution. The adapter snapshots the destination's routing state
first; if the change fails — including after a simulated connection loss —
it observes the routing table and removes a route that landed only because
of this attempt, reporting `rolled_back` honestly. Reconciliation observes
the routing table instead of replaying an interrupted change.