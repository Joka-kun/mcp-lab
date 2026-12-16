# MCP Lab — Upgrade Guide

[Update from a private MCP session using GitHub main or committed local HEAD](docs/self-update.md).

## Beads 1.4.0 is opt-in

The checksum-pinned Linux amd64 and arm64 binaries can be staged in a source
installation. The default and the Compose bundle remain on 1.3.4. Staging
neither changes the active binary nor opens any Beads store:

```bash
./mcp-lab components install beads --version 1.4.0
```

In a dedicated source installation with **no existing Beads stores**, the
operator can select the installed binary with
`./mcp-lab components activate beads 1.4.0 --confirm`. The embedded Dolt
2.6.0 engine is part of the binary; an external Dolt client and server at
2.6.0 or newer are required only for server or proxied-server mode.

**Existing stores need separate maintenance.** Beads 1.4.0 refuses to read or
write an unmigrated 1.3.x store. The schema change is one-way. Before activating
1.4.0, stop every writer, make a cold backup of each workspace-local or
MCP Lab-managed Beads store using the old version, and rehearse restoring
those copies with 1.3.4. For an external server, back up each database on that
server. Keep backups private and outside the stores and the deployment state.
Remove `BD_ALLOW_MIGRATE` and `BD_ALLOW_REMOTE_MIGRATE` from every environment
that runs Beads. Follow the
[upstream 1.4.0 upgrade procedure](https://github.com/gastownhall/beads/releases/tag/v1.4.0)
for the operator's explicit migration, then verify the migrated database with
1.4.0 before resuming writers.

Switching back to 1.3.4 or rolling back the Docker image does not restore Beads
data. If a migrated store needs to be rolled back, restore its pre-upgrade
copy before any 1.3.x binary opens it.

## One command

```bash
cd mcp-lab
git pull            # or check out the target tag
./mcp-lab update
```

`update` runs `scripts/compose-update.sh --confirm`, which:

1. Records the current image and state baseline.
2. Builds the candidate image from the checkout (components checksum-verified).
3. Rehearses the upgrade on a disposable state volume.
4. Snapshots the active state.
5. Recreates the Core service from the candidate image.
6. Verifies Core and bundled component health.
7. On any failed check, restores the prior image and state snapshot
   (automatic rollback; the rollback image tag `mcp-lab:rollback` is retained).

Add `--include-broker` to also refresh the host Broker source on deployments
that run one (requires passwordless sudo).

## Compose clients and managed devices

Keep the installation's overlay list. Use absolute paths in `COMPOSE_FILE` inside the deployment `.env`. An external client can launch Compose from a different directory. To reproduce that launch from the checkout, run the following check before updating.

```sh
root="$(pwd -P)"
(cd / && docker compose --project-directory "$root" config --quiet)
```

Refresh any separately installed [user socket helper](docs/host-terminal.md) from the reviewed revision, including `host_ssh.py` if you enable SSH enrollment. Leave the existing static socket mappings in place. Check the image used by the Compose Broker and any separate Worker daemon. The legacy `--include-broker` option applies only to the standalone systemd broker.

## Version control

- The image is stamped with the checkout Git SHA (`MCP_LAB_GIT_SHA`);
  `lab_status.build_git_sha` reports it and `mcp-lab doctor` flags drift
  against the live checkout.
- Component versions are pinned in `versions/components.lock.json` with
  SHA-256 per architecture; `mcp-lab components list` verifies installed
  binaries against their receipts.
- Never run a floating `latest` tag in production.

## Rollback

`compose-update.sh` retains the baseline image and a state snapshot under the
state root on failure. To roll back manually, re-tag the retained image and
recreate the services:

```bash
docker tag mcp-lab:rollback mcp-lab:local
./mcp-lab restart
```

## After upgrading

```bash
./mcp-lab status      # build_git_sha must equal the checkout HEAD
./mcp-lab doctor      # no git_sha_drift
```

For a custom ChatGPT app, verify the tunnel's exact launch command from its working directory before [refreshing tool metadata](https://developers.openai.com/plugins/deploy/connect-chatgpt#refresh-metadata). Reconnect other clients after a server restart. Adding or removing a device changes the response of `host_targets` and needs no catalog refresh.
