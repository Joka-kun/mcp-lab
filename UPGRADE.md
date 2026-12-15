# MCP Lab — Upgrade Guide

[Update from a private MCP session using GitHub main or committed local HEAD](docs/self-update.md).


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
