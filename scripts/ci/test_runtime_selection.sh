#!/usr/bin/env bash
# Regression: qualification must use Cargo's exact executable, never a stale
# per-install cache. Stub only Cargo and Docker; exercise the real CI entrypoint,
# Git tree checks and receipt writer on a disposable repository.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf -- "$tmp"' EXIT
repo="$tmp/repo"
mkdir -p "$repo/scripts/ci" "$repo/experiments/core-rs" "$repo/versions" \
    "$repo/.github/workflows" "$tmp/bin" "$tmp/stale" "$tmp/fresh path"
cp "$root/scripts/ci/run-checks.sh" "$repo/scripts/ci/run-checks.sh"
for path in experiments/core-rs/Cargo.toml experiments/core-rs/Cargo.lock \
    Dockerfile Dockerfile.worker compose.yaml .github/workflows/ci.yml; do
    : > "$repo/$path"
done
printf '{}\n' > "$repo/versions/components.lock.json"
git -C "$repo" init -q
git -C "$repo" add .
git -C "$repo" -c user.name=Fixture -c user.email=fixture@example.invalid \
    -c commit.gpgsign=false commit -qm base
sha="$(git -C "$repo" rev-parse HEAD)"

for dir in "$tmp/stale" "$tmp/fresh path"; do
    printf '#!/bin/sh\nexit 99\n' > "$dir/mcp-lab-core-spike"
    chmod +x "$dir/mcp-lab-core-spike"
done
export FRESH_BIN="$tmp/fresh path/mcp-lab-core-spike"
export DOCKER_LOG="$tmp/docker.log"
cat > "$tmp/bin/cargo" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
[[ "$1" == build && " $* " == *" --message-format=json-render-diagnostics "* ]]
if [[ "$CARGO_CASE" == failure ]]; then exit 23; fi
jq -nc --arg bin "$FRESH_BIN" '{reason:"compiler-artifact",target:{name:"mcp-lab-core-spike"},executable:$bin}'
if [[ "$CARGO_CASE" == ambiguous ]]; then
    jq -nc --arg bin "$FRESH_BIN" '{reason:"compiler-artifact",target:{name:"mcp-lab-core-spike"},executable:$bin}'
fi
STUB
cat > "$tmp/bin/docker" <<'STUB'
#!/bin/sh
# Stop after runtime selection; never run Docker or later checks.
printf '%s\n' "$*" >> "$DOCKER_LOG"
exit 42
STUB
chmod +x "$tmp/bin/cargo" "$tmp/bin/docker"

for scenario in success failure ambiguous; do
    rm -f -- "$DOCKER_LOG"
    receipt="$tmp/$scenario.json"
    if env -u MCP_LAB_STATE_DIR PATH="$tmp/bin:$PATH" CARGO_CASE="$scenario" \
        MCP_LAB_BIN="$tmp/stale" MCP_LAB_CI_SKIP= \
        MCP_LAB_CI_STATE_DIR="$tmp/state-$scenario" MCP_LAB_CI_RECEIPT="$receipt" \
        bash "$repo/scripts/ci/run-checks.sh" --all "$sha" > "$tmp/$scenario.log" 2>&1; then
        echo "Expected the controlled qualification failure ($scenario)" >&2
        exit 1
    fi
    if [[ "$scenario" == success ]]; then
        jq -e --arg bin "$FRESH_BIN" '.runtime == $bin and .checks["compose-config"] == "fail"' "$receipt" >/dev/null
        test -s "$DOCKER_LOG"
    else
        jq -e '.runtime == "" and .failed == 1 and .checks.qualification == "fail"' "$receipt" >/dev/null
        test ! -e "$DOCKER_LOG"
    fi
done
echo "PASS: fresh Cargo artifact, build failure and ambiguous artifact"
