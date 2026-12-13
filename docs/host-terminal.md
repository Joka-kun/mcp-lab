# Linux terminals for MCP clients

MCP Lab can run one program at a time per connection as a user on the
installation host or on a selected LAN computer. Every device is optional.
Start with one account and add more by name. ChatGPT, Codex and other
harnesses share the same tools. See [the decision record](adr/0029-linux-host-access.md).

**Only enable this for trusted full clients.** Each full client can use the
enrolled accounts, including their files, applications, credentials, groups
and user services. Anyone who can reach the host socket also has this access.
The ordinary launcher uses `setpriv --no-new-privs`. Programs can start
other programs or contact existing services. This feature offers no
isolation from the account itself. The read-only and project-management
profiles deny all three calls. Never use a terminal to bypass project
permissions or a required engineering review.

## Use from a chat

| Full-profile call | Result |
| --- | --- |
| `host_targets()` | Names from the deployment configuration. No network probes. |
| `host_targets(target="Desk")` | Hostname, OS, effective user and home directory on the selected machine. |
| `host_terminal(target="Desk", program="df", args=["-h", "/"])` | Exit code, standard output and standard error as that user. |
| `host_sudo(target="Desk", program="id", args=["-u"])` | Request consent for one exact noninteractive privileged command. |

Ask the agent to list devices, check the selected identity and inspect
the OS before choosing programs. The agent can handle software updates,
disk access and shortcuts with the system's existing tools. No per-program
configuration is needed. The installation runs no updates on the devices.

Use a short program name or an absolute executable path and an array of
literal arguments. Standard program directories and `~/.local/bin` are
searched on the device. System-managed links are preserved. For ordinary
commands `cwd` defaults to the user's home, `stdin_text` supplies optional
UTF-8 input and `timeout_seconds` defaults to 30 (1–600). The controlled
environment contains `HOME`, `PATH`, `TERM` and `LC_ALL`. Each call starts
fresh, without a PTY or shell expansion. Avoid secrets in arguments or
input. Check the return code and treat output as untrusted.

For a desktop shortcut, ask for `xdg-user-dir` with `["DESKTOP"]` on a
desktop machine. Confirm the directory exists and the proposed filename
is free. Use a standard `.desktop` link file with a meaningful name and a
properly encoded file URL. A temporary example can be written with `tee`
and `stdin_text` in an empty scratch directory. Avoid overwriting existing
files. The desktop environment controls launcher trust.

### Privileged commands

The harness receives a form with the target, user, host, resolved program,
exact argument vector, working directory and timeout. It may ask the user
or respond automatically under its own trusted policy. A harness's general
auto-accept preference applies only if that client implements it for MCP
form elicitation. The model has no approval argument. The SDK supports
legacy elicitation and the sealed input-required retry. Missing support,
decline or changed details prevent execution under the previous answer.

The helper accepts a system program, uses `/` as the working directory
and calls `/usr/bin/sudo -n --` with the reviewed arguments and no stdin.
The maximum duration is 600 seconds. OS authorization is still required.
MCP Lab never installs sudo rules or transports a password. If the OS
requires interactive authentication, expect a nonzero result and report
it. Do not retry with a password or change the device's security policy.

## Install on each device

Use a reviewed checkout on a Linux system with a systemd user manager,
`/usr/bin/python3` (3.11 or later), util-linux `setpriv` and, for privileged
commands, `sudo`. Run the following in the repository as the intended
account. Preserve existing custom units before upgrading. No Python
packages, Worker or second MCP Lab installation are needed on a LAN host.

```sh
runtime="$HOME/.local/share/mcp-lab/host-runtime/mcp_lab"
units="$HOME/.config/systemd/user"
sockets="$HOME/.local/state/mcp-lab/hosts"
install -d -m 700 "$runtime" "$sockets"
mkdir -p "$units"
install -m 600 src/mcp_lab/__init__.py src/mcp_lab/_process.py src/mcp_lab/host_terminal.py "$runtime/"
install -m 600 deploy/mcp-lab-host.socket deploy/mcp-lab-host@.service "$units/"
systemctl --user daemon-reload
systemctl --user enable --now mcp-lab-host.socket
```

The listener accepts at most eight simultaneous connections per account.
A short-lived helper serves each connection. Check that the user manager
remains available whenever access is needed. For a local full stdio server,
set `MCP_LAB_HOST_SOCKETS` to a JSON object mapping names to absolute
socket paths in the server's own filesystem. A missing map exposes no
devices. Device names may contain letters in any language, digits, spaces,
dots, hyphens and underscores. Start with a letter or digit and use at most
64 characters. Select the exact name returned by `host_targets`.

## Add LAN devices

The deployment account must be able to reach each remote account over
OpenSSH in batch mode. Verify the server's host key independently and keep
SSH keys on the connecting host. The remote user owns the remote socket.
No TCP listener is added by MCP Lab.

For Compose, determine the **host-mapped Core UID** first. Grant just that
UID directory traversal and socket access on the deployment machine.
For example, if that UID is 65532, apply a default ACL before starting
forwards. Include the explicit ACL for a socket that already exists.

```sh
sockets="$HOME/.local/state/mcp-lab/hosts"
setfacl -m u:65532:x,d:u:65532:rw-,d:g::---,d:o::--- "$sockets"
setfacl -m u:65532:rw- "$sockets/local.sock"
install -d -m 700 "$HOME/.config/mcp-lab"
install -m 600 deploy/mcp-lab-host-forward@.service "$HOME/.config/systemd/user/"
```

Choose a unique short ASCII instance name, for example `desk`. Create
`~/.config/mcp-lab/host-forward-desk.env` with your destination and the
absolute path on that device. A configured SSH alias also works.

```ini
MCP_LAB_HOST_SSH_DESTINATION=operator@workstation
MCP_LAB_HOST_REMOTE_SOCKET=/home/operator/.local/state/mcp-lab/hosts/local.sock
```

```sh
chmod 600 "$HOME/.config/mcp-lab/host-forward-desk.env"
systemctl --user daemon-reload
systemctl --user enable --now mcp-lab-host-forward@desk.service
getfacl "$sockets/local.sock" "$sockets/lan-desk.sock"
```

Check the effective socket ACL for the mapped UID, including after a
restart. Each additional device gets its own instance, environment file
and `lan-<instance>.sock`. The forwarding service reconnects when the
device returns. A configured name alone does not establish connectivity.

## Connect Compose

The optional [overlay](../deploy/compose.hosts.yaml) mounts a dedicated
directory read-only in Core. Keep all other sockets, programs and keys out
of it. Broker and Workers receive no host terminal mounts. Use the actual
absolute directory on your system. Keep your existing deployment overrides
in the file list and append the host overlay. A generic example for `.env`
follows. Keep these settings private and preserve them when reinstalling.

```dotenv
COMPOSE_FILE=compose.yaml:deploy/compose.hosts.yaml
MCP_LAB_HOST_SOCKET_DIR=/home/operator/.local/state/mcp-lab/hosts
MCP_LAB_HOST_SOCKETS='{"Local":"/run/mcp-lab-hosts/local.sock","Desk":"/run/mcp-lab-hosts/lan-desk.sock"}'
```

Run `docker compose config --quiet` and verify the intended project with
`docker compose ps`. Use the same selection for every confirmed update.
An exported `COMPOSE_FILE` overrides the value in `.env`. A machine-specific
file shipped in the repository requires explicit selection.

## Verify and revoke

Reconnect the client after a confirmed rollout. Start with `host_targets`
and `id` with `["-un"]` for each device. Verify status, a temporary working
directory, a small write and read, disk information and a declined sudo
request before making changes. No fallback device or automatic command
retry is used. A JSON request is limited to 64 KiB including escaping.
Each output stream keeps a marked tail of up to 32 KiB so a verbose
operation can finish. On timeout or disconnect the helper requests process
group termination. Earlier writes and external services may persist. Check
effects before retrying.

To revoke access, disable the relevant `mcp-lab-host-forward@desk.service`
and source `mcp-lab-host.socket` with `systemctl --user disable --now`.
Inspect outstanding `mcp-lab-host@*.service` instances separately. Remove
the selected mapping and any stale, inactive forwarded socket. For total
removal, drop the overlay and its settings on the next confirmed rollout,
or unset the mapping for stdio. Project verification remains independent.
