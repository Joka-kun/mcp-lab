#!/usr/bin/env bash
# Build, snapshot, verify and roll back the standalone Compose deployment.
set -Eeuo pipefail

INCLUDE_BROKER=false
CONFIRM=false
EXPECTED_HEAD=""
PREPARED_IMAGE=""
EXPECTED_BASELINE=""
RELEASE_SHA=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --confirm) CONFIRM=true ;;
        --include-broker) INCLUDE_BROKER=true ;;
        --prepared-image|--expected-baseline|--release-sha)
            [[ $# -ge 2 && -n "$2" ]] || exit 2
            case "$1" in
                --prepared-image) PREPARED_IMAGE="$2" ;;
                --expected-baseline) EXPECTED_BASELINE="$2" ;;
                --release-sha) RELEASE_SHA="$2" ;;
            esac
            shift
            ;;
        --expected-head)
            if [[ $# -lt 2 || -n "$EXPECTED_HEAD" || ! "$2" =~ ^([0-9a-f]{40}|[0-9a-f]{64})$ ]]; then
                echo "--expected-head requires one full Git commit SHA" >&2
                exit 2
            fi
            EXPECTED_HEAD="$2"
            shift
            ;;
        *) echo "Unknown argument: $1" >&2; echo "Usage: scripts/compose-update.sh --confirm [--include-broker] [--expected-head SHA]" >&2; exit 2 ;;
    esac
    shift
done
if [[ "${CONFIRM:-}" != true ]]; then
    echo "Usage: scripts/compose-update.sh --confirm [--include-broker] [--expected-head SHA]" >&2
    echo "Builds the local Compose image, verifies it on disposable state, snapshots the active state, then updates or restores the previous image and state." >&2
    echo "With --include-broker: also updates the Host Execution Broker source and restarts its service." >&2
    exit 2
fi

if [[ -n "$PREPARED_IMAGE$EXPECTED_BASELINE$RELEASE_SHA" ]]; then
    [[ -n "$EXPECTED_HEAD" && "$RELEASE_SHA" =~ ^([0-9a-f]{40}|[0-9a-f]{64})$ &&
       "$PREPARED_IMAGE" =~ ^sha256:[0-9a-f]{64}$ && "$EXPECTED_BASELINE" =~ ^sha256:[0-9a-f]{64}$ ]] || exit 2
else
    RELEASE_SHA="$EXPECTED_HEAD"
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

# Check persistent source drift; this is not an immutable build context.
require_expected_head() {
    [[ -z "$EXPECTED_HEAD" ]] && return 0
    local checkout current changes
    if ! checkout="$(git -C "$root" rev-parse --show-toplevel)" ||
       [[ "$checkout" != "$root" ]] ||
       ! current="$(git -C "$root" rev-parse --verify 'HEAD^{commit}')" ||
       [[ "$current" != "$EXPECTED_HEAD" ]]; then
        echo "Expected Git HEAD $EXPECTED_HEAD does not match the rollout checkout" >&2
        return 1
    fi
    if ! changes="$(GIT_OPTIONAL_LOCKS=0 git -C "$root" status --porcelain --untracked-files=normal --ignore-submodules=none)" ||
       [[ -n "$changes" ]]; then
        echo "Guarded rollout requires a clean Git checkout" >&2
        return 1
    fi
}

require_expected_head || exit 1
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
if [[ -n "$PREPARED_IMAGE" ]]; then
    [[ -n "$container" && "$baseline_id" == "$EXPECTED_BASELINE" ]] || exit 1
    [[ "$(docker image inspect --format '{{.Id}}' "$PREPARED_IMAGE")" == "$PREPARED_IMAGE" ]] || exit 1
fi
# The Compose sidecar shares the immutable Core image. Never run the legacy
# host-systemd update against this topology or proceed from a mismatched pair.
sidecar=false
services="$("${compose[@]}" config --services)"
if grep -Fxq broker <<<"$services"; then
    sidecar=true
    if [[ "$INCLUDE_BROKER" == true ]]; then
        echo "Legacy --include-broker is not supported with a Compose Broker" >&2
        exit 1
    fi
    broker_container="$("${compose[@]}" ps --all -q broker)"
    if [[ -z "$container" || -z "$broker_container" ]]; then
        echo "Compose Core and Broker containers must both exist before update" >&2
        exit 1
    fi
    broker_image="$(docker inspect --format '{{.Image}}' "$broker_container")"
    if [[ "$broker_image" != "$baseline_id" ]]; then
        echo "Compose Core and Broker image identities differ; refusing update" >&2
        exit 1
    fi
    broker_health="$(docker inspect --format '{{.State.Health.Status}}' "$broker_container")"
    if [[ "$broker_health" != healthy ]]; then
        echo "Compose Broker is not healthy; refusing update" >&2
        exit 1
    fi
    if ! "${compose[@]}" exec -T mcp /opt/mcp-lab/.venv/bin/python -c '
from mcp_lab.broker import query_broker_capacity
capacity = query_broker_capacity()
if not capacity or capacity.get("status") != "ok" or capacity.get("current", {}).get("workers") != 0:
    raise SystemExit(1)
'; then
        echo "Compose Broker is busy or unreachable; refusing update" >&2
        exit 1
    fi
fi
stamp="$(date -u +%Y%m%dT%H%M%S%NZ)"
rollback_ref="mcp-lab:rollback"
backup_path="$state_root/upgrade-backup-$stamp"
baseline_tagged=false
snapshot_ready=false
rollback_registry_blocked=false
stop_attempted=false
core_stopped=false
broker_stop_attempted=false
broker_stopped=false
broker_db_backup="$backup_path-broker"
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
    "requested_git_sha": sys.argv[6] or None,
    "verified_git_sha": sys.argv[6] if sys.argv[1] == "updated" and sys.argv[6] else None,
    "broker_backup": sys.argv[4] + "-broker" if sys.argv[7] == "true" else None,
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
' "$outcome" "$baseline_id" "$candidate_id" "$backup_path" "$state_root/update-history.jsonl" "$RELEASE_SHA" "$sidecar"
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

# Both services must be stopped before snapshot or restore.
broker_database() {
    "${compose[@]}" run --rm --no-deps --entrypoint /opt/mcp-lab/.venv/bin/python mcp -c '
import hashlib, os, shutil, sqlite3, stat, sys, tempfile
from contextlib import closing
from pathlib import Path
action, destination, stamp = sys.argv[1:]
root = Path(os.environ["MCP_LAB_STATE_DIR"]).parent
bundle = Path(destination)
data = root / "broker"
db = data / "broker.sqlite3"
if bundle.parent != root or data.is_symlink() or not data.is_dir():
    raise ValueError("unexpected Broker state root")
def regular(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError("unsafe Broker state file: " + path.name)
def digest(path):
    regular(path)
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()
def check(path):
    regular(path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("Broker SQLite integrity check failed")
        if conn.execute("SELECT COUNT(*) FROM broker_reservations").fetchone()[0]:
            raise ValueError("Broker still has active reservations")
        if conn.execute("SELECT COUNT(*) FROM broker_intents WHERE state = ?", ("running",)).fetchone()[0]:
            raise ValueError("Broker still has running intents")
if action == "backup":
    regular(db)
    if bundle.exists() or bundle.is_symlink():
        raise ValueError("Broker backup already exists")
    with tempfile.TemporaryDirectory(dir=root) as temporary:
        stage = Path(temporary) / "bundle"
        stage.mkdir(mode=0o700)
        target = stage / "broker.sqlite3"
        target.touch(mode=0o600)
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as source, closing(sqlite3.connect(target)) as target_db:
            source.backup(target_db)
        check(target)
        receipt = stage / "sha256"
        receipt.touch(mode=0o600)
        receipt.write_text(digest(target), encoding="ascii")
        stage.rename(bundle)
elif action == "restore":
    if bundle.is_symlink() or not bundle.is_dir():
        raise ValueError("missing Broker backup")
    receipt = bundle / "sha256"
    regular(receipt)
    snapshot = bundle / "broker.sqlite3"
    if receipt.read_text(encoding="ascii") != digest(snapshot):
        raise ValueError("Broker backup checksum mismatch")
    check(snapshot)
    failed = root / ("broker-candidate-failed-" + stamp)
    paths = [data / name for name in ("broker.sqlite3", "broker.sqlite3-wal", "broker.sqlite3-shm", "broker.sqlite3-journal")]
    for path in paths:
        if path.exists() or path.is_symlink():
            regular(path)
    with tempfile.TemporaryDirectory(dir=data) as temporary:
        restored = Path(temporary) / "broker.sqlite3"
        restored.touch(mode=0o600)
        shutil.copyfile(snapshot, restored)
        check(restored)
        failed.mkdir(mode=0o700)
        for path in paths:
            if path.exists():
                path.rename(failed / path.name)
        os.replace(restored, db)
else:
    raise ValueError("invalid Broker snapshot operation")
' "$1" "$broker_db_backup" "$stamp"
}

stop_sidecar() {
    local containers id status
    "${compose[@]}" stop broker || return
    containers="$("${compose[@]}" ps --all -q broker)" || return
    for id in $containers; do
        status="$(docker inspect --format '{{.State.Status}}' "$id")" || return
        case "$status" in
            created|exited|dead) ;;
            *) echo "Broker is not stopped ($status); refusing state changes" >&2; return 1 ;;
        esac
    done
}

start_services() {
    local expected="$1" service id
    shift
    if [[ "$sidecar" == true ]]; then
        "${compose[@]}" up -d --no-deps "$@" --wait --wait-timeout 60 broker || return
    fi
    "${compose[@]}" up -d --no-deps "$@" mcp || return
    if [[ "$sidecar" == true ]]; then
        for service in mcp broker; do
            id="$("${compose[@]}" ps --all -q "$service")" || return
            [[ -n "$id" && "$(docker inspect --format '{{.Image}}' "$id")" == "$expected" ]] || return 1
        done
        "${compose[@]}" exec -T mcp /opt/mcp-lab/.venv/bin/python -c '
from mcp_lab.broker import query_broker_capacity
capacity = query_broker_capacity()
if not capacity or capacity.get("status") != "ok":
    raise SystemExit(1)
' || return
    fi
}

check_registry_before_rollback() {
    # A registry-only bundle cannot restore these live entries. Check them
    # with both Compose services stopped, before touching the registry, Broker
    # or active image tag. Do not inspect their contents or run Beads.
    "${compose[@]}" run --rm --no-deps --entrypoint /opt/mcp-lab/.venv/bin/python mcp -I -S -B -c '
import os, stat
from pathlib import Path

state = Path(os.environ.get("MCP_LAB_STATE_DIR", ""))
try:
    if not state.is_absolute() or state == state.parent or not stat.S_ISDIR(state.lstat().st_mode):
        raise ValueError()
    for name in ("beads", "migrated"):
        try:
            (state / name).lstat()
        except FileNotFoundError:
            continue
        raise SystemExit(
            "Automatic rollback blocked: private Beads state or migration receipts are not in the snapshot. "
            "Keep the active registry and the backup. Verify compatibility before recovery (docs/recovery.md)."
        )
except (OSError, ValueError):
    raise SystemExit("Automatic rollback blocked: cannot inspect the active registry (docs/recovery.md).")
'
}

rollback_state() {
    stop_core || return
    if [[ "$sidecar" == true ]]; then
        stop_sidecar || return
    fi
    if ! check_registry_before_rollback; then
        rollback_registry_blocked=true
        return 1
    fi
    docker tag "$baseline_id" "$image_ref" || return
    if [[ "$sidecar" == true ]]; then
        broker_database restore || return
    fi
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
    start_services "$baseline_id" --force-recreate || return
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
        if [[ "$broker_stop_attempted" == true && "$broker_stopped" != true ]]; then
            echo "Broker stop could not be verified; refusing automatic restart or state changes" >&2
        elif [[ "$broker_stopped" == true ]]; then
            start_services "$baseline_id" || echo "Baseline pair restart failed" >&2
        elif [[ "$stop_attempted" != true || "$core_stopped" == true ]]; then
            "${compose[@]}" up -d --no-deps mcp || true
        else
            echo "Core stop could not be verified; refusing automatic restart or state changes" >&2
        fi
    fi
    # Do not roll back only the legacy Broker if the registry gate refused.
    if [[ "$rollback_registry_blocked" != true ]]; then
        rollback_broker || echo "WARNING: Broker rollback failed. Manual intervention may be required." >&2
    fi
    exit "$code"
}
trap 'recover_on_error "$?"' ERR
trap 'recover_on_error 130' INT
trap 'recover_on_error 143' TERM

# Recheck after deployment preflight, before retag/build.
require_expected_head || exit 1
docker tag "$baseline_id" "$rollback_ref"
baseline_tagged=true
# Stamp the candidate image with the checkout revision it is built from.
export MCP_LAB_GIT_SHA="${EXPECTED_HEAD:-$(git -C "$root" rev-parse HEAD 2>/dev/null || echo unknown)}"
if [[ -n "$PREPARED_IMAGE" ]]; then
    docker tag "$PREPARED_IMAGE" "$image_ref"
else
    "${compose[@]}" build mcp
fi
candidate_id="$(docker image inspect --format '{{.Id}}' "$image_ref")"
if [[ -n "$PREPARED_IMAGE" && "$candidate_id" != "$PREPARED_IMAGE" ]]; then
    echo "Prepared image identity mismatch" >&2
    exit 1
fi
if [[ "$candidate_id" == "$baseline_id" ]]; then
    echo "candidate image is identical to the installed image" >&2
    exit 1
fi
# Source drift before stop needs only tag restoration, not live rollback.
guard_after_build() {
    if ! require_expected_head; then
        docker tag "$baseline_id" "$image_ref" ||
            echo "Could not restore the original image tag; retained $rollback_ref" >&2
        exit 1
    fi
}
guard_after_build
MCP_LAB_BASELINE_IMAGE="$baseline_id" \
MCP_LAB_CANDIDATE_IMAGE="$candidate_id" \
    "$root/scripts/ci/accept_upgrade.sh"
guard_after_build

# A Compose one-shot uses the persistent named volume, so it remains mounted
# even when the long-lived MCP service has no connected stdio client.
stop_attempted=true
stop_core
core_stopped=true
if [[ "$sidecar" == true ]]; then
    "${compose[@]}" run --rm --no-deps --entrypoint /opt/mcp-lab/.venv/bin/python mcp -c '
from mcp_lab.broker import query_broker_capacity
capacity = query_broker_capacity()
if not capacity or capacity.get("status") != "ok" or capacity.get("current", {}).get("workers") != 0:
    raise SystemExit(1)
'
    broker_stop_attempted=true
    stop_sidecar
    broker_stopped=true
fi
"${compose[@]}" run --rm --no-deps mcp backup create "$backup_path"
"${compose[@]}" run --rm --no-deps mcp backup verify "$backup_path" >/dev/null
if [[ "$sidecar" == true ]]; then
    broker_database backup
fi
snapshot_ready=true

# Update broker BEFORE updating Core (Core is stopped at this point,
# broker is independent and can be safely restarted).
update_broker

start_services "$candidate_id" --force-recreate
"${compose[@]}" exec -T mcp mcp-lab status >/dev/null
"${compose[@]}" exec -T mcp mcp-lab components health >/dev/null

if [[ -n "$EXPECTED_HEAD" ]]; then
    # Verify the running container rather than trusting its tag or build argument.
    "${compose[@]}" exec -T mcp /opt/mcp-lab/.venv/bin/python -c '
import asyncio, sys
from mcp import Client
from mcp_lab.server import create_server
from mcp_lab.status import lab_status_snapshot
status = lab_status_snapshot()
if (status.get("build_git_sha") != sys.argv[1] or status.get("core_status") != "ready"
        or status.get("state_status") != "ready"):
    raise SystemExit("deployed revision or readiness does not match the confirmed plan")
async def verify_catalog():
    required = {"dev_session_open", "dev_queue", "dev_publish_preview", "dev_submit_patch", "dev_review"}
    for profile in ({}, {"read_only": True}, {"project_management": True}):
        async with Client(create_server(**profile)) as client:
            tools = {tool.name for tool in (await client.list_tools()).tools}
            if not required.issubset(tools):
                raise SystemExit("incomplete MCP developer catalog")
asyncio.run(asyncio.wait_for(verify_catalog(), timeout=45))
' "$RELEASE_SHA"
fi

record_audit updated || echo "warning: update succeeded but its local audit entry could not be written" >&2

trap - ERR
printf 'Updated Core: %s -> %s\n' "$baseline_id" "$candidate_id"
if [[ "$INCLUDE_BROKER" == true ]]; then
    printf 'Updated Broker source: %s -> %s\n' "$broker_target" "$broker_source"
fi
printf 'Rollback image: %s\nState backup: %s\n' "$rollback_ref" "$backup_path"
if [[ "$sidecar" == true ]]; then
    printf 'Broker SQLite backup: %s\n' "$broker_db_backup"
fi
if [[ "$INCLUDE_BROKER" == true ]]; then
    printf 'Broker backup: %s\n' "$broker_backup_path"
fi
