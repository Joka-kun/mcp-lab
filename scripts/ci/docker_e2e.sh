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
image="mcp-lab:e2e-$sha"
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
    rm -rf -- "$state"
}
trap cleanup EXIT

mkdir -p "$state/run" "$state/broker" "$state/projects"
# Cleanup must cover helpers that fail after partially changing state.
state_init_attempted=1
docker run --rm --pull=never --user 0:0 --entrypoint sh -v "$state:/state" "$image" -c \
    'chown -R 65532:65532 /state && chmod 700 /state'

echo "== docker_e2e: compose up =="
compose_up_attempted=1
docker compose up -d >/dev/null

echo "== docker_e2e: waiting for broker health =="
deadline=$((SECONDS + 90))
until docker compose ps --format '{{.Name}} {{.Health}}' 2>/dev/null | grep -q 'mcp-lab-broker-1 healthy$'; do
    if (( SECONDS > deadline )); then
        docker compose ps >&2
        docker compose logs broker >&2
        echo "broker did not become healthy" >&2
        exit 1
    fi
    sleep 2
done

echo "== docker_e2e: broker socket + worker round-trip over the socket =="
docker run --rm --network=none -v "$state:/state" python:3.12-alpine python3 - \
    /state/run/broker.sock "$image" <<'PY'
import json, socket, sys, time
socket_path, image = sys.argv[1], sys.argv[2]

def call(request):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.connect(socket_path)
        s.sendall(json.dumps(request).encode() + b"\n")
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
        return json.loads(buf)

health = call({"operation": "health"})
assert health["ok"] is True, health

start = call({
    "operation": "worker.start",
    "image": image,
    "argv": ["sh", "-c", "echo e2e-ok"],
    "idempotency_key": "e2e-roundtrip",
})
assert start["ok"] is True, start
worker_id = start["result"]["worker_id"]

state = None
for _ in range(60):
    status = call({"operation": "worker.status", "worker_id": worker_id})
    assert status["ok"] is True, status
    state = status["result"]["state"]
    if state in ("done", "failed", "cancelled"):
        break
    time.sleep(1)
assert state == "done", f"worker never completed: {state}"

result = call({"operation": "worker.result", "worker_id": worker_id})
assert result["ok"] is True, result
assert "e2e-ok" in result["result"]["stdout"], result
print("round-trip ok")
PY

echo "== docker_e2e: audit trail =="
docker run --rm --network=none -v "$state:/state" python:3.12-alpine python3 - \
    /state/broker/broker.sqlite3 <<'PY'
import sqlite3, sys
con = sqlite3.connect(sys.argv[1])
count = con.execute("SELECT COUNT(*) FROM broker_audit").fetchone()[0]
assert count > 0, "broker audit is empty"
print(f"audit rows: {count}")
PY

echo "== docker_e2e: PASS =="