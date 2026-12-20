#!/usr/bin/env bash
# Rehearse the live registry and offline rollback on a disposable Docker volume.
set -euo pipefail
: "${MCP_LAB_BASELINE_IMAGE:?set to the installed image reference}"
: "${MCP_LAB_CANDIDATE_IMAGE:?set to the candidate image reference}"
baseline="$(docker image inspect --format '{{.Id}}' "$MCP_LAB_BASELINE_IMAGE")"
candidate="$(docker image inspect --format '{{.Id}}' "$MCP_LAB_CANDIDATE_IMAGE")"
test "$baseline" != "$candidate"
volume="$(docker volume create)"
trap 'docker volume rm "$volume" >/dev/null' EXIT
run() {
    local image="$1" entrypoint="$2"
    shift 2
    docker run --rm -i --pull never --network none --read-only --cap-drop ALL \
        --security-opt no-new-privileges --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m \
        --env MCP_LAB_STATE_DIR=/state/registry --env MCP_LAB_BROKER_SOCKET=/state/run/broker.sock \
        --volume "$volume:/state" --entrypoint "$entrypoint" "$image" "$@"
}
docker run --rm --pull never --network none --user 0:0 --volume "$volume:/state" \
    --entrypoint /bin/sh "$baseline" -c 'chown 65532:65532 /state && chmod 700 /state'
run "$baseline" mcp-lab registry init
snapshot="$(cat "$(dirname "$0")/../registry-snapshot.sh")"
bundle=/state/upgrade-backup-20261219T000000Z
run "$baseline" /bin/sh -eu -c "$snapshot" sh create "$bundle"
run "$candidate" /bin/sh -eu -c "$snapshot" sh verify "$bundle"
run "$candidate" mcp-lab status | grep -q '"state_status": "ready"'
run "$candidate" /usr/bin/env MCP_LAB_ROOT=/opt/mcp-lab mcp-lab components health >/dev/null
run "$candidate" /bin/sh -eu -c 'echo candidate > /state/registry/candidate-marker'
run "$candidate" /bin/sh -eu -c "$snapshot" sh restore "$bundle"
run "$baseline" /bin/sh -eu -c 'test ! -e /state/registry/candidate-marker'
run "$candidate" mcp-lab status | grep -q '"state_status": "ready"'
printf 'PASS: offline registry upgrade and rollback (%s → %s)\n' "$baseline" "$candidate"
