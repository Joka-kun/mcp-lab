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
        docker run --rm --pull=never --user 0:0 --entrypoint sh -v "$state:/state" "$image" -c 'chmod -R 777 /state' >/dev/null 2>&1 || true
        docker run --rm --pull=never --user 0:0 --entrypoint sh -v "$state:/state" "$image" -c "chown -R $(id -u):$(id -g) /state" >/dev/null 2>&1 || true
    fi
    docker image rm "$image" "$probe" >/dev/null 2>&1 || true
    rm -rf -- "$state"
}
trap cleanup EXIT

mkdir -m 700 -p "$state/run" "$state/broker" "$state/projects"
# Cleanup must cover helpers that fail after partially changing state.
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
echo "== docker_e2e: PASS =="
