#!/usr/bin/env bash
# Build, snapshot, verify and roll back the standalone Compose deployment.
set -Eeuo pipefail

INCLUDE_BROKER=false
while [[ $# -gt 0 ]]; do
    case "$1" in
        --confirm) CONFIRM=true ;;
        --include-broker) INCLUDE_BROKER=true ;;
        *) echo "Unknown argument: $1" >&2; echo "Usage: scripts/compose-update.sh --confirm [--include-broker]" >&2; exit 2 ;;
    esac
    shift
done
if [[ "${CONFIRM:-}" != true ]]; then
    echo "Usage: scripts/compose-update.sh --confirm [--include-broker]" >&2
    echo "Builds the local Compose image, verifies it on disposable state, snapshots the active state, then updates or restores the previous image and state." >&2
    echo "With --include-broker: also updates the Host Execution Broker source and restarts its service." >&2
    exit 2
fi

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
image_ref="${MCP_LAB_IMAGE:-mcp-lab:local}"
if [[ ! "$image_ref" =~ ^[A-Za-z0-9._/:@-]+$ || "$image_ref" == -* ]]; then
    echo "MCP_LAB_IMAGE must be a plain local image reference" >&2
    exit 2
fi

# Let Docker Compose select files normally: COMPOSE_FILE from the shell or
# the checkout's .env takes precedence, with Compose's standard default otherwise.
# Do not source .env; Compose itself loads it for its own configuration.
compose=(docker compose --project-directory "$root")
# The state root comes from the deployment .env so backups and the update
# history land beside the rest of the state, not at a hardcoded path.
state_root="$(sed -n 's/^MCP_LAB_STATE_ROOT=//p' "$root/.env" 2>/dev/null | head -1 || true)"
: "${state_root:=/var/lib/mcp-lab/.state}"
# Serialize concurrent updates: the snapshot, image retag and state restore
# are not atomic, so a second run must fail fast rather than interleave. The
# lock lives in the checkout (always operator-writable) because a rootful
# install makes the state root container-owned (65532:65532, mode 2710).
exec 9>"$root/.compose-update.lock" || { echo "Cannot open the update lock in $root" >&2; exit 2; }
if ! flock -n 9; then
    echo "Another compose-update.sh run holds $root/.compose-update.lock" >&2
    exit 2
fi

"${compose[@]}" config --quiet
# A tunnel or stdio launcher may run outside the checkout. Verify persistent
# file selections from an unrelated directory before changing the deployment.
if [[ ! -v COMPOSE_FILE ]] && grep -Eq '^[[:space:]]*(export[[:space:]]+)?COMPOSE_FILE[[:space:]]*=' "$root/.env"; then
    if ! (cd / && "${compose[@]}" config --quiet); then
        echo "Compose preflight failed outside the checkout." >&2
        echo "Use absolute paths for all COMPOSE_FILE entries in $root/.env and keep the same overlays." >&2
        exit 1
    fi
fi

container="$("${compose[@]}" ps --all -q mcp)"
if [[ -z "$container" ]]; then
    filters=(
        --filter "label=com.docker.compose.project.working_dir=$root"
        --filter "label=com.docker.compose.service=mcp"
    )
    other_core="$(docker ps -aq "${filters[@]}")"
    if [[ -n "$other_core" ]]; then
        echo "Core containers exist for this checkout, but the selected Compose configuration has no Core service container." >&2
        echo "Check COMPOSE_FILE in your shell or $root/.env; set it to the Compose file(s) used by this installation." >&2
        exit 1
    fi
fi
if [[ -n "$container" ]]; then
    baseline_id="$(docker inspect --format '{{.Image}}' "$container")"
else
    baseline_id="$(docker image inspect --format '{{.Id}}' "$image_ref")"
fi
stamp="$(date -u +%Y%m%dT%H%M%S%NZ)"
rollback_ref="mcp-lab:rollback"
backup_path="$state_root/upgrade-backup-$stamp"
baseline_tagged=false
snapshot_ready=false
stop_attempted=false
core_stopped=false
broker_backup_path="$state_root/broker-backup-$stamp"
broker_source="$root/src/mcp_lab"
broker_target="/var/lib/mcp-lab/broker/src/mcp_lab"
broker_updated=false
broker_update_started=false

update_broker() {
    if [[ "$INCLUDE_BROKER" != true ]]; then
        return 0
    fi
    echo "Updating Host Execution Broker source..."
    # Verify sudo access is available for broker operations
    if ! sudo -n true 2>/dev/null; then
        echo "ERROR: --include-broker requires passwordless sudo access." >&2
        echo "Configure sudoers or run without --include-broker for Core-only update." >&2
        return 1
    fi
    # Backup current broker source
    if [[ -d "$broker_target" ]]; then
        sudo cp -a "$broker_target" "$broker_backup_path"
        broker_update_started=true
    else
        echo "WARNING: Broker source directory does not exist at $broker_target" >&2
        return 1
    fi
    # Update broker source (rsync with --delete to match repo exactly)
    sudo rsync -a --delete "$broker_source/" "$broker_target/"
    # Ensure correct ownership
    sudo chown -R 65532:65532 "$broker_target"
    # Restart broker service
    sudo systemctl restart mcp-lab-broker.service
    # Wait for broker to be ready
    sleep 2
    # Verify broker health via socket
    if ! sudo -u mcp-lab-broker python3 -c "
import socket, json, sys
try:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(5)
        s.connect('/run/mcp-lab/broker.sock')
        s.sendall(b'{\"operation\": \"health\"}\n')
        data = s.recv(65536)
        result = json.loads(data.decode().strip())
        if result.get('ok') and result.get('result', {}).get('status') == 'ok':
            print('Broker health: OK')
            sys.exit(0)
        print(f'Broker health check failed: {result}')
        sys.exit(1)
except Exception as e:
    print(f'Broker health check error: {e}')
    sys.exit(1)
" 2>&1; then
        echo "ERROR: Broker health verification failed after update." >&2
        return 1
    fi
    broker_updated=true
    echo "Broker updated and verified successfully."
}

rollback_broker() {
    if [[ "$broker_update_started" != true ]]; then
        return 0
    fi
    echo "Rolling back Broker source (update was started)..."
    if [[ -d "$broker_backup_path" ]]; then
        sudo rm -rf "$broker_target" || return
        sudo cp -a "$broker_backup_path" "$broker_target" || return
        sudo chown -R 65532:65532 "$broker_target" || return
        sudo systemctl restart mcp-lab-broker.service || return
        sleep 2
        # Verify rollback health
        if ! sudo -u mcp-lab-broker python3 -c "
import socket, json, sys
try:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(5)
        s.connect('/run/mcp-lab/broker.sock')
        s.sendall(b'{\"operation\": \"health\"}\n')
        data = s.recv(65536)
        result = json.loads(data.decode().strip())
        if result.get('ok') and result.get('result', {}).get('status') == 'ok':
            print('Broker rollback health: OK')
            sys.exit(0)
        print(f'Broker rollback health check failed: {result}')
        sys.exit(1)
except Exception as e:
    print(f'Broker rollback health check error: {e}')
    sys.exit(1)
" 2>&1; then
            echo "WARNING: Broker rollback completed but health verification failed." >&2
            return 1
        else
            echo "Broker rolled back and verified successfully."
        fi
    else
        echo "ERROR: Broker backup not found at $broker_backup_path. Manual intervention required." >&2
        return 1
    fi
}

record_audit() {
    local outcome="$1"
    "${compose[@]}" run --rm --no-deps --entrypoint /opt/mcp-lab/.venv/bin/python mcp -c '
import json, os, stat, sys
from datetime import datetime, timezone
path = sys.argv[5]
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
' "$outcome" "$baseline_id" "$candidate_id" "$backup_path" "$state_root/update-history.jsonl"
}

stop_core() {
    local containers container status
    "${compose[@]}" stop mcp || return
    containers="$("${compose[@]}" ps --all -q mcp)" || return
    for container in $containers; do
        status="$(docker inspect --format '{{.State.Status}}' "$container")" || return
        case "$status" in
            created|exited|dead) ;;
            *) echo "Core is not stopped ($status); refusing to modify its state" >&2; return 1 ;;
        esac
    done
}

rollback_state() {
    stop_core || return
    docker tag "$baseline_id" "$image_ref" || return
    "${compose[@]}" run --rm --no-deps --entrypoint /bin/sh mcp -eu -c '
        backup=$2
        failed="${MCP_LAB_STATE_DIR}-candidate-failed-$1"
        if [ -e "$failed" ] || [ -L "$failed" ]; then
            echo "refusing to overwrite retained failed candidate state: $failed" >&2
            exit 1
        fi
        mv "$MCP_LAB_STATE_DIR" "$failed"
        mcp-lab backup restore "$backup"
    ' sh "$stamp" "$backup_path" || return
    "${compose[@]}" up -d --no-deps --force-recreate mcp || return
    "${compose[@]}" exec -T mcp mcp-lab status >/dev/null || return
    record_audit rolled_back || echo "warning: rollback succeeded but its local audit entry could not be written" >&2
    printf 'Restored baseline image %s and state snapshot %s\n' "$baseline_id" "$backup_path"
}

recover_on_error() {
    local code=$1
    trap - ERR INT TERM
    if [[ "$snapshot_ready" == true ]]; then
        if ! rollback_state; then
            echo "Automatic Core rollback failed. Retained baseline image: $rollback_ref; state snapshot: $backup_path" >&2
        fi
    elif [[ "$baseline_tagged" == true ]]; then
        docker tag "$baseline_id" "$image_ref" || true
        if [[ "$stop_attempted" != true || "$core_stopped" == true ]]; then
            "${compose[@]}" up -d --no-deps mcp || true
        else
            echo "Core stop could not be verified; refusing automatic restart or state changes" >&2
        fi
    fi
    # Rollback broker if it was updated
    rollback_broker || echo "WARNING: Broker rollback failed. Manual intervention may be required." >&2
    exit "$code"
}
trap 'recover_on_error "$?"' ERR
trap 'recover_on_error 130' INT
trap 'recover_on_error 143' TERM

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
stop_attempted=true
stop_core
core_stopped=true
"${compose[@]}" run --rm --no-deps mcp backup create "$backup_path"
"${compose[@]}" run --rm --no-deps mcp backup verify "$backup_path" >/dev/null
snapshot_ready=true

# Update broker BEFORE updating Core (Core is stopped at this point,
# broker is independent and can be safely restarted).
update_broker

"${compose[@]}" up -d --no-deps --force-recreate mcp
"${compose[@]}" exec -T mcp mcp-lab status >/dev/null
"${compose[@]}" exec -T mcp mcp-lab components health >/dev/null

record_audit updated || echo "warning: update succeeded but its local audit entry could not be written" >&2

trap - ERR
printf 'Updated Core: %s -> %s\n' "$baseline_id" "$candidate_id"
if [[ "$INCLUDE_BROKER" == true ]]; then
    printf 'Updated Broker source: %s -> %s\n' "$broker_target" "$broker_source"
fi
printf 'Rollback image: %s\nState backup: %s\n' "$rollback_ref" "$backup_path"
if [[ "$INCLUDE_BROKER" == true ]]; then
    printf 'Broker backup: %s\n' "$broker_backup_path"
fi
