## Why

The owner needs the same terminal on the Linux deployment host and on personal LAN computers from ChatGPT and other harnesses. The agent determines the OS and chooses the installed tools. Adding a product API for each driver, VM, shortcut or package manager would require product releases for ordinary administration.

## What Changes

Expose explicit host discovery, direct program execution and separately confirmed sudo. The operator enrolls a personal Linux account once. There is no per-command setup. Keep the optional bridge disabled until enrolled. After the one-time setup the user can add a Linux device from chat with a display name and an existing SSH destination. No persistent installation or per-device configuration on the remote account is required. Ship a portable GitHub installation, with deployment-specific names, addresses, identities and file selections supplied by the operator.

## Capabilities

### New Capabilities
- `linux-host-terminal` gives trusted full MCP clients the selected user's operating-system authority via bounded structured requests.

## Impact

MCP catalog, shared process supervision, opt-in user socket activation, OpenSSH and Compose configuration, operator documentation and tests. No new database or hardware-specific control plane.
