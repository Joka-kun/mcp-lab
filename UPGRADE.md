# MCP Lab — Upgrade Guide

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