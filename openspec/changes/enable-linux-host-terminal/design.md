## Context

Base 60edd118cc63d79eeabe5ef600d1dab1f10f44d854583a50cdcbd4f810dff598. Beads mcplab-c417d8462d8cd9d3 and mcplab-a08d797f3381a3ca. The user's follow-up on 2026-12-13 supersedes a prototype that required an alias for every command. Production Core and Docker Broker are offline. Commands inside Core see the wrong machine.

## Goals / Non-Goals

One account per explicit target. Allow the agent to inspect the machine, choose available programs and handle terminal-oriented work including user files, software and shortcuts. No interactive password transport, driver registry, VM layer, remote command string or packet-level host discovery.

## Decisions

Use operator-mapped Unix sockets with systemd Accept=yes per Linux user. Forward LAN sockets through existing strictly pinned OpenSSH. Carry one structured request per connection. The host resolves a program name from standard executable directories and invokes a fixed launcher with an argument vector. Use the existing process supervisor and bounded output. No extra long-running Python process. The host map uses operator-selected Unicode display names directly. A single user unit template supports multiple independent forwards. Compose includes only the explicitly selected overlays. Protect existing deployments from accidentally updating the wrong Compose project. OS-managed executable symlinks remain intact. Show a short, readable command with the exact approval details.

Use a separate sudo operation. Bind MCP form elicitation to the target, account, working directory and exact resolved command using the pinned SDK for modern and legacy clients. Allow trusted harness automation through the same response path. Refuse missing approval, changed requests and interactive passwords. Never grant new OS rights at installation. The personal terminal is an explicit trust grant for every full client with socket access. Exclude read-only and project-management clients.

## Risks / Trade-offs

Full account access can modify user data, scripts, credentials and user services. OS permissions, including existing groups and daemon access, determine the actual authority. An application can itself run other applications. A form on the named sudo tool is not a security sandbox for user-level programs. Restrict socket ACLs and expose only to trusted full clients. Tools must treat command output as untrusted. A timeout does not roll back earlier writes. Disable by removing mounts and stopping user units.
