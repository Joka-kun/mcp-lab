#!/usr/bin/env bash
# Rehearse a version change on a fresh Docker volume.
set -euo pipefail

: "${MCP_LAB_BASELINE_IMAGE:?set to the installed image reference}"
: "${MCP_LAB_CANDIDATE_IMAGE:?set to the candidate image reference}"
baseline="$(docker image inspect --format '{{.Id}}' "$MCP_LAB_BASELINE_IMAGE")"
candidate="$(docker image inspect --format '{{.Id}}' "$MCP_LAB_CANDIDATE_IMAGE")"
test "$baseline" != "$candidate"
volume="$(docker volume create)"
trap 'docker volume rm "$volume" >/dev/null' EXIT
storage=/var/lib/mcp-lab/.state
repo="$storage/repo"

run() {
    local image="$1" entrypoint="$2"
    shift 2
    docker run --rm --pull never --network none --read-only --cap-drop ALL \
        --security-opt no-new-privileges --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m \
        --volume "$volume:$storage" --entrypoint "$entrypoint" "$image" "$@"
}
field() {
    python3 -c 'import json,sys; print(json.load(sys.stdin)[sys.argv[1]])' "$1"
}

run "$baseline" /bin/sh -eu -c '
    repo="$1"
    mkdir "$repo"
    git -C "$repo" init -q
    printf "before\n" > "$repo/value"
    git -C "$repo" add value
    git -C "$repo" -c user.name=Fixture -c user.email=fixture@example.invalid commit -qm base
    cat > "$repo/change.patch" <<PATCH
diff --git a/value b/value
--- a/value
+++ b/value
@@ -1 +1 @@
-before
+after
PATCH
' sh "$repo"

workspace="$(run "$baseline" mcp-lab workspace add upgrade-fixture "$repo" | field id)"
id="$(run "$baseline" mcp-lab workflow start --workspace-id "$workspace" --request 'Update value' \
    --check /usr/local/bin/python -c 'from pathlib import Path; assert Path("value").read_text() == "after\n"' | field id)"
run "$baseline" mcp-lab workflow resume "$id" --patch "$repo/change.patch" >/dev/null
original="$(run "$baseline" mcp-lab workflow status "$id")"
test "$(field status <<<"$original")" = verified
run "$baseline" /bin/sh -eu -c 'cp -a "$MCP_LAB_STATE_DIR" "$MCP_LAB_STATE_DIR-before"'

test "$(run "$candidate" mcp-lab workflow status "$id")" = "$original"
run "$candidate" mcp-lab backup create "$storage/candidate-backup" >/dev/null
run "$candidate" mcp-lab backup verify "$storage/candidate-backup" >/dev/null
new_id="$(run "$candidate" mcp-lab workflow start --workspace-id "$workspace" --request 'Candidate-only run' \
    --check /usr/local/bin/python -c 'print("checked")' | field id)"
test "$id" != "$new_id"

run "$baseline" /bin/sh -eu -c '
    mv "$MCP_LAB_STATE_DIR" "$MCP_LAB_STATE_DIR-candidate"
    mv "$MCP_LAB_STATE_DIR-before" "$MCP_LAB_STATE_DIR"
'
test "$(run "$baseline" mcp-lab workflow status "$id")" = "$original"
if run "$baseline" mcp-lab workflow status "$new_id" >/dev/null 2>&1; then
    echo "candidate-only run appeared after rollback" >&2
    exit 1
fi
printf 'PASS: offline upgrade and rollback (%s → %s)\n' "$baseline" "$candidate"
