#!/usr/bin/env bash
# Build, snapshot, verify and roll back the standalone Compose deployment.
set -Eeuo pipefail

if [[ "${1:-}" != "--confirm" || $# -ne 1 ]]; then
    echo "Usage: scripts/compose-update.sh --confirm" >&2
    echo "Builds the local Compose image, verifies it on disposable state, snapshots the active state, then updates or restores the previous image and state." >&2
    exit 2
fi

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
image_ref="${MCP_LAB_IMAGE:-mcp-lab:local}"
if [[ ! "$image_ref" =~ ^[A-Za-z0-9._/:@-]+$ || "$image_ref" == -* ]]; then
    echo "MCP_LAB_IMAGE must be a plain local image reference" >&2
    exit 2
fi
# Default compose file detection (compose.yaml + compose.override.yaml): the
# deployment's project name and volume layout come from the override, so an
# explicit base-only -f would resolve a different project and operate on the
# wrong stack.
compose=(docker compose --project-directory "$root")
"${compose[@]}" config --quiet

container="$("${compose[@]}" ps -q mcp)"
if [[ -n "$container" ]]; then
    baseline_id="$(docker inspect --format '{{.Image}}' "$container")"
else
    baseline_id="$(docker image inspect --format '{{.Id}}' "$image_ref")"
fi
stamp="$(date -u +%Y%m%dT%H%M%S%NZ)"
rollback_ref="mcp-lab:rollback"
backup_path="/var/lib/mcp-lab/.state/upgrade-backup-$stamp"
baseline_tagged=false
snapshot_ready=false

record_audit() {
    local outcome="$1"
    "${compose[@]}" run --rm --no-deps --entrypoint /opt/mcp-lab/.venv/bin/python mcp -c '
import json, os, stat, sys
from datetime import datetime, timezone
path = "/var/lib/mcp-lab/.state/update-history.jsonl"
record = {
    "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    "status": sys.argv[1],
    "baseline_image_id": sys.argv[2],
    "candidate_image_id": sys.argv[3],
    "backup": sys.argv[4],
}
fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
try:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077:
        raise PermissionError("update history must be a private regular file")
    with os.fdopen(fd, "a", encoding="utf-8") as stream:
        fd = -1
        stream.write(json.dumps(record, sort_keys=True) + "\n")
finally:
    if fd >= 0:
        os.close(fd)
' "$outcome" "$baseline_id" "$candidate_id" "$backup_path"
}

rollback_state() {
    "${compose[@]}" stop mcp >/dev/null 2>&1 || true
    docker tag "$baseline_id" "$image_ref"
    "${compose[@]}" run --rm --no-deps --entrypoint /bin/sh mcp -eu -c '
        backup=$1
        failed="${MCP_LAB_STATE_DIR}-candidate-failed-$1"
        if [ -e "$failed" ] || [ -L "$failed" ]; then
            echo "refusing to overwrite retained failed candidate state: $failed" >&2
            exit 1
        fi
        mv "$MCP_LAB_STATE_DIR" "$failed"
        mcp-lab backup restore "$backup"
    ' sh "$stamp" "$backup_path"
    "${compose[@]}" up -d --no-deps --force-recreate mcp
    "${compose[@]}" exec -T mcp mcp-lab status >/dev/null
    record_audit rolled_back || echo "warning: rollback succeeded but its local audit entry could not be written" >&2
    printf 'Restored baseline image %s and state snapshot %s\n' "$baseline_id" "$backup_path"
}

recover_on_error() {
    local code=$?
    trap - ERR
    if [[ "$snapshot_ready" == true ]]; then
        if ! rollback_state; then
            echo "Automatic rollback failed. Retained baseline image: $rollback_ref; state snapshot: $backup_path" >&2
        fi
    elif [[ "$baseline_tagged" == true ]]; then
        docker tag "$baseline_id" "$image_ref" || true
        "${compose[@]}" up -d --no-deps mcp || true
    fi
    exit "$code"
}
trap recover_on_error ERR INT TERM

docker tag "$baseline_id" "$rollback_ref"
baseline_tagged=true
# Stamp the candidate image with the checkout revision it is built from.
export MCP_LAB_GIT_SHA="$(git -C "$root" rev-parse HEAD 2>/dev/null || echo unknown)"
"${compose[@]}" build mcp
candidate_id="$(docker image inspect --format '{{.Id}}' "$image_ref")"
if [[ "$candidate_id" == "$baseline_id" ]]; then
    echo "candidate image is identical to the installed image" >&2
    exit 1
fi
MCP_LAB_BASELINE_IMAGE="$baseline_id" \
MCP_LAB_CANDIDATE_IMAGE="$candidate_id" \
    "$root/scripts/ci/accept_upgrade.sh"

# A Compose one-shot uses the persistent named volume, so it remains mounted
# even when the long-lived MCP service has no connected stdio client.
"${compose[@]}" stop mcp >/dev/null 2>&1 || true
"${compose[@]}" run --rm --no-deps mcp backup create "$backup_path"
"${compose[@]}" run --rm --no-deps mcp backup verify "$backup_path" >/dev/null
snapshot_ready=true

"${compose[@]}" up -d --no-deps --force-recreate mcp
"${compose[@]}" exec -T mcp mcp-lab status >/dev/null
"${compose[@]}" exec -T mcp mcp-lab components health >/dev/null

record_audit updated || echo "warning: update succeeded but its local audit entry could not be written" >&2

trap - ERR
printf 'Updated %s -> %s\nRollback image: %s\nState backup: %s\n' \
    "$baseline_id" "$candidate_id" "$rollback_ref" "$backup_path"
