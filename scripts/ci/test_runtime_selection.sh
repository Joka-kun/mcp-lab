#!/usr/bin/env bash
# Regression: qualification must use Cargo's exact executable, never a stale
# per-install cache. Stub only Cargo and Docker; exercise the real CI entrypoint,
# Git tree checks and receipt writer on a disposable repository.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf -- "$tmp"' EXIT
repo="$tmp/repo"
escaped_dir="$tmp/"$'fresh "quoted"\\tab\tline\nend'
mkdir -p "$repo/scripts/ci" "$repo/experiments/core-rs" "$repo/versions" \
    "$repo/.github/workflows" "$tmp/bin" "$tmp/stale" "$tmp/fresh path" "$escaped_dir"
cp "$root/scripts/ci/run-checks.sh" "$repo/scripts/ci/run-checks.sh"
cp "$root/scripts/ci/test-operator-snapshots.sh" "$repo/scripts/ci/"
cp "$root/scripts/registry-snapshot.sh" "$root/scripts/broker-snapshot.sh" "$repo/scripts/"

# The image case must reach the stamp check without invoking a nested suite.
for path in experiments/core-rs/Cargo.toml experiments/core-rs/Cargo.lock \
    Dockerfile Dockerfile.worker compose.yaml .github/workflows/ci.yml \
    scripts/ci/test_runtime_selection.sh scripts/compose-update.sh scripts/ci/accept_upgrade.sh; do
    : > "$repo/$path"
done
printf '{}\n' > "$repo/versions/components.lock.json"
git -C "$repo" init -q
git -C "$repo" add .
git -C "$repo" -c user.name=Fixture -c user.email=fixture@example.invalid \
    -c commit.gpgsign=false commit -qm base
sha="$(git -C "$repo" rev-parse HEAD)"

for dir in "$tmp/stale" "$tmp/fresh path" "$escaped_dir"; do
    printf '#!/bin/sh\nexit 99\n' > "$dir/mcp-lab-core-spike"
    chmod +x "$dir/mcp-lab-core-spike"
done
export DOCKER_LOG="$tmp/docker.log"
export FIXTURE_IMAGE_ID="sha256:$(printf '%064x' 1)"
cat > "$tmp/bin/cargo" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
# Only the image-selection scenario stubs the preceding Cargo checks.
if [[ "$CARGO_CASE/$1" == image/test && -n "${MCP_LAB_PARITY_REPORT:-}" ]]; then
    jq -n '{tool_count:89,summary:{total:89,failed:0},
        tools:([range(89) | {key:tostring,value:{passed:true}}] | from_entries)}' > "$MCP_LAB_PARITY_REPORT"
fi
case "$CARGO_CASE/$1" in image/fmt|image/clippy|image/test) exit 0;; esac
[[ "$1" == build && " $* " == *" --message-format=json-render-diagnostics "* ]]
if [[ "$CARGO_CASE" == failure ]]; then exit 23; fi
jq -nc --arg bin "$FRESH_BIN" '{reason:"compiler-artifact",target:{name:"mcp-lab-core-spike"},executable:$bin}'
if [[ "$CARGO_CASE" == ambiguous ]]; then
    jq -nc --arg bin "$FRESH_BIN" '{reason:"compiler-artifact",target:{name:"mcp-lab-core-spike"},executable:$bin}'
fi
STUB
cat > "$tmp/bin/docker" <<'STUB'
#!/bin/sh
printf '%s\n' "$*" >> "$DOCKER_LOG"
# Normally stop at compose-config. For image, stop just after image inspection.
if [ "$CARGO_CASE" = image ]; then
    case "$1 $2 $3" in
        'compose config --quiet'|'compose build --build-arg'|'image rm --no-prune') exit 0;;
        'compose config --format')
            jq -nc --arg name "${MCP_LAB_IMAGE:-fixture-default}" '{services:{mcp:{image:$name}}}'
            exit $?;;
        'image inspect --format') printf '%s\n' "$FIXTURE_IMAGE_ID"; exit 0;;
    esac
fi
exit 42
STUB
chmod +x "$tmp/bin/cargo" "$tmp/bin/docker"

for scenario in success failure ambiguous image escaped; do
    rm -f -- "$DOCKER_LOG"
    receipt="$tmp/$scenario.json"
    state="$tmp/state-$scenario"
    export FRESH_BIN="$tmp/fresh path/mcp-lab-core-spike"
    if [[ "$scenario" == escaped ]]; then
        FRESH_BIN="$escaped_dir/mcp-lab-core-spike"
        state="$tmp/"$'state "quoted"\\tab\tline\nend'
    fi
    if env -u MCP_LAB_STATE_DIR PATH="$tmp/bin:$PATH" CARGO_CASE="$scenario" \
        MCP_LAB_BIN="$tmp/stale" MCP_LAB_CI_SKIP= \
        MCP_LAB_CI_STATE_DIR="$state" MCP_LAB_CI_RECEIPT="$receipt" \
        bash "$repo/scripts/ci/run-checks.sh" --all "$sha" > "$tmp/$scenario.log" 2>&1; then
        echo "Expected the controlled qualification failure ($scenario)" >&2
        exit 1
    fi
    jq -e --arg sha "$sha" --arg state "$state" \
        '.git_sha == $sha and .state_dir == $state and .failed == 1' "$receipt" >/dev/null
    if [[ "$scenario" == image ]]; then
        jq -e --arg bin "$FRESH_BIN" --arg id "$FIXTURE_IMAGE_ID" \
            '.runtime == $bin and .image_id == $id and .checks["docker-build"] == "pass"
             and .checks["docker-stamp"] == "fail"' "$receipt" >/dev/null
    elif [[ "$scenario" == success || "$scenario" == escaped ]]; then
        jq -e --arg bin "$FRESH_BIN" \
            '.runtime == $bin and (has("image_id") | not) and .checks["compose-config"] == "fail"' \
            "$receipt" >/dev/null
        test -s "$DOCKER_LOG"
    else
        jq -e '.runtime == "" and (has("image_id") | not) and .checks.qualification == "fail"' \
            "$receipt" >/dev/null
        test ! -e "$DOCKER_LOG"
    fi
done
echo "PASS: exact Cargo artifact, failure receipts, image identity and escaped paths"
