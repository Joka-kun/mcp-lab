#!/usr/bin/env bash
# Compose-up Docker E2E: build the immutable image, bring the stack up on a
# disposable state root, wait for Broker health, run one worker round-trip
# through the Broker socket, assert the socket and the audit trail, then tear
# the stack down. Hermetic: all state lives under a fresh /tmp directory.
set -euo pipefail
trap 'echo "docker_e2e: failed at line ${LINENO}: ${BASH_COMMAND}" >&2' ERR

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root"

sha="$(git rev-parse --verify 'HEAD^{commit}')"
export COMPOSE_PROJECT_NAME="mcp-lab-e2e-$$"
export MCP_LAB_DOCKER_GID="$(stat -c %g /var/run/docker.sock)"
image="mcp-lab:e2e-$sha-$$"
probe="mcp-lab:probe-$sha-$$"
export MCP_LAB_IMAGE="$image"
echo "== docker_e2e: building $image @ $sha =="
MCP_LAB_GIT_SHA="$sha" docker compose build mcp >/dev/null

state="$(mktemp -d /tmp/mcp-lab-e2e-XXXXXX)"
export MCP_LAB_STATE_ROOT="$state"
export MCP_LAB_ROOT="$state"
state_init_attempted=0
compose_up_attempted=0
cleanup() {
    if (( compose_up_attempted )); then
        docker compose down -v --remove-orphans >/dev/null 2>&1 || true
    fi
    if (( state_init_attempted )); then
        docker run --rm --pull=never --user 0:0 --entrypoint sh -v "$state:/state" "$image" -c "chown -R $(id -u):$(id -g) /state" >/dev/null 2>&1 || true
    fi
    docker image rm "$image" "$probe" >/dev/null 2>&1 || true
    rm -rf -- "$state"
}
trap cleanup EXIT

mkdir -m 700 -p "$state/run" "$state/broker" "$state/projects"
# Cleanup must cover helpers that fail after partially changing state.
# Two independent approved Beads attempts on the same registered HEAD.
# Preserve a dirty worktree to detect accidental application to the source.
export MCP_LAB_PROJECTS_ROOT="$state/projects"
workspace=a0000000-0000-4000-8000-000000000001
repo="$state/projects/batch"
db="$state/registry/state.sqlite3"
mkdir -m 700 "$state/registry"
touch "$state/registry.maintenance.lock" "$db"
chmod 600 "$state/registry.maintenance.lock" "$db"
git init -q "$repo"
git -C "$repo" -c user.name=Smoke -c user.email=smoke@example.invalid commit --allow-empty -qm base
base=$(git -C "$repo" rev-parse HEAD)
sqlite3 "$db" <<SQL
PRAGMA user_version=12;
CREATE TABLE workspaces(id TEXT PRIMARY KEY, root_path TEXT, name_key TEXT, name TEXT, created_at TEXT);
INSERT INTO workspaces VALUES('$workspace','$repo','batch','batch','2026-01-01');
CREATE TABLE workflow_runs(id TEXT PRIMARY KEY, status TEXT, payload TEXT, attempt_id TEXT);
SQL
for n in 1 2; do
    rid=$(printf '%032x' "$n")
    folder="$state/registry/runs/$rid/attempt-1"
    (umask 077; mkdir -p "$folder")
    echo "worker-$n" > "$repo/file-$n"
    git -C "$repo" add "file-$n"
    tree=$(git -C "$repo" write-tree)
    git -C "$repo" diff --cached --full-index > "$folder/candidate.patch"
    chmod 600 "$folder/candidate.patch"
    digest=$(sha256sum "$folder/candidate.patch" | cut -d' ' -f1)
    git -C "$repo" reset -q HEAD -- "file-$n"
    sqlite3 "$db" <<SQL
INSERT INTO workflow_runs VALUES('$rid','verified',json_object(
'id','$rid','workspace_id','$workspace','workspace_path','$repo','base_commit','$base',
'beads_task','lab-$n','status','verified','result_sha256','$digest',
'review',json_object('decision','approved','verified_tree','$tree'),
'attempts',json_array(json_object('input','patch','id','attempt','verified_tree','$tree','check_exit_code',0))
),'attempt');
SQL
done
git -C "$repo" add file-1 file-2
expected=$(git -C "$repo" write-tree)
git -C "$repo" reset -q HEAD -- file-1 file-2
state_init_attempted=1
docker run --rm --pull=never --user 0:0 --entrypoint sh -v "$state:/state" "$image" -c \
    'chown -R 65532:65532 /state && chmod 700 /state'

echo "== docker_e2e: compose up =="
compose_up_attempted=1
docker compose up --no-build -d >/dev/null

echo "== docker_e2e: waiting for broker health =="
deadline=$((SECONDS + 90))
until docker compose ps --format '{{.Name}} {{.Health}}' 2>/dev/null | grep -qx "$COMPOSE_PROJECT_NAME-broker-1 healthy"; do
    if (( SECONDS > deadline )); then
        docker compose ps >&2
        docker compose logs broker >&2
        echo "broker did not become healthy" >&2
        exit 1
    fi
    sleep 2
done

echo "== docker_e2e: broker socket + worker round-trip over the socket =="
docker build --target broker-probe -t "$probe" . > /dev/null
docker run --rm --network=none --user 65532:65532 --cap-drop=ALL --read-only \
    -v "$state:/state:ro" "$probe" "$image"
docker compose ps --status running --services | grep -qx mcp
echo "== docker_e2e: automatic project integration =="
result="/var/lib/mcp-integrations/$workspace.json"
deadline=$((SECONDS + 65))
until docker compose exec -T integration test -s "$result"; do
    if (( SECONDS > deadline )); then
        docker compose logs integration >&2
        exit 1
    fi
    sleep 2
done
docker compose exec -T integration cat "$result" | jq -e --arg expected "$expected" '
  .proposed_tree == $expected and (.sources | length) == 2 and
  .verified == false and .requires_review == true' >/dev/null
echo "== docker_e2e: PASS =="
