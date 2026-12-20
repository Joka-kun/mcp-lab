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
if [[ ${MCP_LAB_QUALIFY_NATIVE_CONTAINER:-0} == 1 ]]; then
    bash scripts/ci/test-native-container-isolation.sh --confirm-host-profile "$image"
fi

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

mkdir -p "$state/native-dl"
docker run --rm --network none --entrypoint cat "$image" /opt/mcp-lab/components/beads/1.4.0/linux_amd64/bin/bd > "$state/native-dl/bd"
PI_SCRATCH_DIR="$state" MCP_LAB_E2E_IMAGE="$image" cargo +1.99.1 test --locked --manifest-path experiments/core-rs/Cargo.toml --test qualification e2e_workflow_docker:: -- --ignored --test-threads=1
rm -f "$state/native-dl/bd"
rmdir "$state/native-dl"

docker run --rm --network none --read-only --cap-drop ALL --user "$(id -u):$(id -g)" \
    -v "$state:/state" "$image" registry init
# Two independent approved Beads attempts on the same registered HEAD.
# Preserve a dirty worktree to detect accidental application to the source.
export MCP_LAB_PROJECTS_ROOT="$state/projects"
workspace=a0000000-0000-4000-8000-000000000001
project=b0000000-0000-4000-8000-000000000001
# Discovery-only policy; these test values must not dispatch a Worker.
export MCP_LAB_TEST_PROFILES_JSON='{"rust-test":{"worker_image":"local-rust","check":["/usr/bin/cargo","test"]},"mixed-test":{"worker_image":"local-mixed","check":["/usr/bin/test"]}}'
export MCP_LAB_DEFAULT_TEST_PROFILE=rust-test
export MCP_LAB_WORKSPACE_TEST_PROFILES_JSON="$(jq -nc --arg id "$workspace" '{($id):"mixed-test"}')"
repo="$state/projects/batch"
db="$state/registry/state.sqlite3"
git init -q "$repo"
git -C "$repo" -c user.name=Smoke -c user.email=smoke@example.invalid commit --allow-empty -qm base
base=$(git -C "$repo" rev-parse HEAD)
sqlite3 "$db" <<SQL
INSERT INTO workspaces(id, root_path, name_key, name, created_at)
VALUES('$workspace','$repo','batch','batch','2026-01-01');
INSERT INTO projects(id,name,workspace_id)
VALUES('$project','batch','$workspace');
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
INSERT INTO workflow_runs(id,status,payload,attempt_id) VALUES('$rid','verified',json_object(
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
mkdir -p "$repo/openspec/changes/smoke" "$repo/openspec/specs"
printf 'schema: spec-driven\n' > "$repo/openspec/changes/smoke/.openspec.yaml"
printf '# Compose OpenSpec smoke\n' > "$repo/openspec/changes/smoke/proposal.md"
artifact_digest=$(sha256sum "$repo/openspec/changes/smoke/proposal.md" | cut -d' ' -f1)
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
echo "== docker_e2e: scoped workspace observer =="
coproc OBSERVER { timeout 45 docker compose exec -T mcp mcp-lab server run --live-workspace-read-only; }
observer_pid=$OBSERVER_PID
exec {observer_in}>&"${OBSERVER[1]}" {observer_out}<&"${OBSERVER[0]}"
# Close the original input descriptor so closing observer_in delivers EOF.
original_input=${OBSERVER[1]}
exec {original_input}>&-
observer_request() {
    local id="$1" request="$2" reply
    printf '%s\n' "$request" >&"$observer_in"
    while IFS= read -r -t 10 reply <&"$observer_out"; do
        if jq -e --argjson id "$id" '.id == $id and has("result")' <<<"$reply" >/dev/null; then
            printf '%s\n' "$reply"
            return 0
        fi
        jq -e '.method == "notifications/tools/list_changed"' <<<"$reply" >/dev/null || return 1
    done
    return 1
}
observer_request 1 '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"compose","version":"1"}}}' >/dev/null
printf '%s\n' '{"jsonrpc":"2.0","method":"notifications/initialized","params":{}}' >&"$observer_in"
request_id=1
for tool in workspace_metadata_status workspace_migration_status workspace_unregister_preview dev_test_profiles; do
    request_id=$((request_id + 1))
    request=$(jq -nc --argjson seq "$request_id" --arg name "$tool" --arg id "$workspace" '{jsonrpc:"2.0",id:$seq,method:"tools/call",params:{name:$name,arguments:{workspace_id:$id}}}')
    observer_request "$request_id" "$request" | jq -e --arg name "$tool" --arg id "$workspace" '
      .result.structuredContent |
      if $name == "workspace_metadata_status" then .workspace_id == $id and .beads.status == "missing" and .openspec.location == "workspace" and .openspec.readable
      elif $name == "workspace_migration_status" then .workspace_id == $id and .status == "not migrated"
      elif $name == "dev_test_profiles" then . == {"default_profile_id":"mixed-test","profiles":[{"id":"mixed-test","default":true},{"id":"rust-test","default":false}]}
      else .id == $id and .found and .path_available end' >/dev/null
done
request_id=$((request_id + 1))
request=$(jq -nc --argjson seq "$request_id" '{jsonrpc:"2.0",id:$seq,method:"tools/call",params:{name:"dev_test_profiles",arguments:{}}}')
observer_request "$request_id" "$request" | jq -e '
  .result.structuredContent == {"default_profile_id":"rust-test","profiles":[{"id":"mixed-test","default":false},{"id":"rust-test","default":true}]}' >/dev/null
request_id=$((request_id + 1))
request=$(jq -nc --argjson seq "$request_id" --arg id "$workspace" '{jsonrpc:"2.0",id:$seq,method:"tools/call",params:{name:"openspec_read_artifact",arguments:{workspace_id:$id,change:"smoke",artifact:"proposal"}}}')
observer_request "$request_id" "$request" | jq -e --arg id "$workspace" --arg sha "$artifact_digest" '
  .result.structuredContent | .workspace_id == $id and .sha256 == $sha and
  .content == "# Compose OpenSpec smoke\n" and .path == "openspec/changes/smoke/proposal.md"' >/dev/null
exec {observer_in}>&-
wait "$observer_pid"
exec {observer_out}<&-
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
echo "== docker_e2e: operational registry rename =="
coproc WRITER { timeout 45 docker compose exec -T mcp mcp-lab server run --live-writable; }
writer_pid=$WRITER_PID
exec {observer_in}>&"${WRITER[1]}" {observer_out}<&"${WRITER[0]}"
original_input=${WRITER[1]}
exec {original_input}>&-
observer_request 1 '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"compose","version":"1"}}}' >/dev/null
printf '%s\n' '{"jsonrpc":"2.0","method":"notifications/initialized","params":{}}' >&"$observer_in"
rename_request() {
    jq -nc --argjson seq "$1" --arg id "$workspace" --arg name "$2" --arg confirm "$3" '{jsonrpc:"2.0",id:$seq,method:"tools/call",params:{name:"workspace_rename",arguments:{workspace_id:$id,name:$name,confirm_name:$confirm}}}'
}
observer_request 2 "$(rename_request 2 batch-renamed wrong)" | jq -e '.result.isError == true' >/dev/null
observer_request 3 "$(rename_request 3 batch-renamed batch)" | jq -e '.result.structuredContent.name == "batch-renamed"' >/dev/null
docker compose exec -T mcp mcp-lab project show "$project" | jq -e '.name == "batch-renamed"' >/dev/null
observer_request 4 "$(rename_request 4 batch batch-renamed)" | jq -e '.result.structuredContent.name == "batch"' >/dev/null
observer_request 5 '{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"developer_components","arguments":{}}}' | jq -e '
  .result.structuredContent.result |
  (map(.id) | sort) == ["beads","codebase-memory","openspec","superpowers"] and
  all(.[]; .integrity_verified == false and .integrity == "not_checked" and
      (.id == "superpowers" or .installed == true))' >/dev/null
# The operator CLI performs the full executable SHA-256 verification.
docker compose exec -T -e MCP_LAB_ROOT=/opt/mcp-lab mcp mcp-lab components list | jq -e '
  (map(.id) | sort) == ["beads","codebase-memory","openspec","superpowers"] and
  all(.[] | select(.id != "superpowers"); .installed == true and .integrity_verified == true)
' >/dev/null
docker compose exec -T mcp mcp-lab project show "$project" | jq -e '.name == "batch"' >/dev/null
exec {observer_in}>&-
wait "$writer_pid"
exec {observer_out}<&-
echo "== docker_e2e: PASS =="
