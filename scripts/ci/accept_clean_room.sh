#!/usr/bin/env bash
# Verify a prebuilt MCP Lab image with fresh state, no network and no host mounts.
set -euo pipefail

: "${MCP_LAB_IMAGE:?set to the candidate image tag or ID}"
image_id="$(docker image inspect --format '{{.Id}}' "$MCP_LAB_IMAGE")"
image_arch="$(docker image inspect --format '{{.Architecture}}' "$MCP_LAB_IMAGE")"
engine_arch="$(docker info --format '{{.Architecture}}')"
case "$image_arch" in
    amd64) expected_arch=linux/amd64 ;;
    arm64) expected_arch=linux/arm64 ;;
    *) echo "unsupported image architecture: $image_arch" >&2; exit 1 ;;
esac
case "$engine_arch" in
    x86_64|amd64) engine_platform=linux/amd64 ;;
    aarch64|arm64) engine_platform=linux/arm64 ;;
    *) echo "unsupported Docker Engine architecture: $engine_arch" >&2; exit 1 ;;
esac
if [[ "$engine_platform" != "$expected_arch" ]]; then
    echo "native engine/image architecture mismatch: engine=$engine_platform image=$expected_arch" >&2
    exit 1
fi
if [[ -n "${MCP_LAB_EXPECTED_PLATFORM:-}" && "$expected_arch" != "$MCP_LAB_EXPECTED_PLATFORM" ]]; then
    echo "image platform mismatch: expected $MCP_LAB_EXPECTED_PLATFORM, got $expected_arch" >&2
    exit 1
fi

volume="$(docker volume create --label=mcp-lab.acceptance=clean-room)"
cleanup() { docker volume rm "$volume" >/dev/null; }
trap cleanup EXIT

run_image() {
    docker run --rm --pull=never --platform "$expected_arch" --network=none \
        --read-only --cap-drop=ALL --security-opt no-new-privileges \
        --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m \
        --volume "$volume:/var/lib/mcp-lab/.state" \
        "$image_id" "$@"
}

status="$(run_image status)"
python3 - "$status" <<'PY'
import json
import sys

status = json.loads(sys.argv[1])
assert status["product"] == "MCP Lab", status
assert status["core_status"] == "ready", status
assert status["state_status"] == "ready", status
assert status["developer_component_count"] == 4, status
assert status["registered_workspace_count"] == 0, status
PY

# Verify bundled binaries without downloads, writes to the image, or service startup.
health="$(run_image components health)"
python3 - "$health" <<'PY'
import json
import sys

items = json.loads(sys.argv[1])
assert {item["component"] for item in items} == {"beads", "openspec", "codebase-memory"}, items
assert all(item["status"] == "healthy" for item in items), items
PY

docker run --rm -i --pull=never --platform "$expected_arch" --network=none \
    --read-only --cap-drop=ALL --security-opt no-new-privileges \
    --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m \
    --volume "$volume:/var/lib/mcp-lab/.state" \
    --env MCP_LAB_STDIO_COMMAND=mcp-lab \
    --env 'MCP_LAB_STDIO_ARGS=["server","run","--read-only"]' \
    --env MCP_LAB_CONTAINER_MODE=1 \
    --env MCP_LAB_READ_ONLY=1 \
    --entrypoint /opt/mcp-lab/.venv/bin/python \
    "$image_id" - < scripts/ci/smoke_mcp_inventory.py

printf 'PASS: offline clean-room image (%s, %s)\n' "$image_id" "$expected_arch"
