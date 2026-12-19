#!/usr/bin/env bash
# Single source of MCP Lab CI check procedures (Rust-only).
#
# Local mode runs this script directly; GitHub mode (.github/workflows/ci.yml)
# calls the same script so both modes execute identical checks. Every result is
# reported against the exact Git SHA under test and a qualification receipt is
# written binding the result to SHA, tree and environment.
#
# The script is self-sufficient: it selects the Rust Core artifact from Cargo,
# bootstraps the Developer Ecosystem if it is not yet installed, and exports the
# environment the smoke procedures expect. It never depends on Python or a
# global toolchain beyond cargo.
#
# Environment overrides:
#   MCP_LAB_CI_STATE_DIR  state root for the checks (default: fresh mktemp)
#   MCP_LAB_CI_RECEIPT    qualification receipt path (default: <state>/ci-receipt.json)
#   MCP_LAB_CI_SKIP       space-separated check names to skip (e.g. "docker-build")
#   MCP_LAB_STATE_DIR     state registry used by the checks; defaults to a
#                         fresh run-scoped registry under the run's state
#                         directory.
set -euo pipefail
trap 'echo "run-checks: command failed at line ${LINENO}: ${BASH_COMMAND}" >&2' ERR

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root"

mode="${1:-checks}"
sha="$(git rev-parse --verify 'HEAD^{commit}')"
tree="$(git rev-parse --verify "$sha^{tree}")"
# The Rust Core is the single executable surface. Qualification requires the
# Rust sources and the shared deployment/config files to exist in the commit.
require_runtime_tree() {
    local path entry
    for path in \
        experiments/core-rs/Cargo.toml experiments/core-rs/Cargo.lock \
        Dockerfile Dockerfile.worker compose.yaml versions/components.lock.json \
        .github/workflows/ci.yml
    do
        entry="$(git ls-tree "$sha" -- "$path")" || return 1
        if [[ "$entry" != "100644 blob "* && "$entry" != "100755 blob "* ]]; then
            echo "Qualification requires tracked regular file: $path" >&2
            return 1
        fi
        if [[ ! -f "$path" || -L "$path" ]]; then
            echo "Qualification checkout is missing regular file: $path" >&2
            return 1
        fi
    done
}
require_runtime_tree
state="${MCP_LAB_CI_STATE_DIR:-$(mktemp -d)}"
receipt="${MCP_LAB_CI_RECEIPT:-$state/ci-receipt.json}"
mkdir -p "$state" "$(dirname "$receipt")"
export MCP_LAB_ROOT="$root"
registry="${MCP_LAB_STATE_DIR:-$state/run-$$.registry/registry}"
mkdir -p "$registry"
chmod 700 "$state" "$registry"
export MCP_LAB_STATE_DIR="$registry"
logs="$state/logs"
mkdir -p "$logs"

# Never trust a per-install executable left by another checkout revision.
# Cargo identifies the executable for this source tree, including custom target
# directories. Its fingerprint cache still avoids unnecessary recompilation.
rust_bin=""
export GITHUB_WORKSPACE="$root"

pass=0
fail=0
skip=0
declare -a results=()
skipped="${MCP_LAB_CI_SKIP:-}"

is_skipped() { case " $skipped " in *" $1 "*) return 0;; *) return 1;; esac; }

check() {
    local name="$1"; shift
    if is_skipped "$name"; then
        echo "SKIP $name (requested)"
        results+=("$name skip 0")
        skip=$((skip + 1))
        return 0
    fi
    local log="$logs/$name.log"
    local started=$SECONDS
    if "$@" 2>&1 | tee "$log"; then
        echo "PASS $name ($((SECONDS - started))s)"
        results+=("$name pass $((SECONDS - started))")
        pass=$((pass + 1))
    else
        echo "FAIL $name ($((SECONDS - started))s): tail of $log" >&2
        tail -n 40 "$log" >&2
        results+=("$name fail $((SECONDS - started))")
        fail=$((fail + 1))
        if [[ "$mode" == --all ]]; then exit 1; fi
    fi
}

maybe() {
    local name="$1"; shift
    if is_skipped "$name"; then
        echo "SKIP $name (requested)"; results+=("$name skip 0"); skip=$((skip + 1)); return 0
    fi
    local started=$SECONDS
    if ! command -v "$1" >/dev/null 2>&1; then
        echo "SKIP $name (precondition not met)"
        results+=("$name skip $((SECONDS - started))")
        skip=$((skip + 1))
        return 0
    fi
    check "$name" "$@"
}

# The EXIT trap also reports missing prerequisites, so it cannot depend on jq.
# Preserve UTF-8 bytes; Bash strings cannot contain NUL.
json_string() {
    local LC_ALL=C text=$1 control escaped
    text=${text//\\/\\\\}
    text=${text//\"/\\\"}
    while [[ $text =~ [[:cntrl:]] ]]; do
        control=${BASH_REMATCH[0]}
        printf -v escaped '\\u%04x' "'$control"
        text=${text//"$control"/"$escaped"}
    done
    printf '"%s"' "$text"
}

# Write the qualification receipt as JSON without depending on Python.
write_receipt() {
    local status=$?
    if [[ -n "$probe_root" ]]; then
        rm -rf -- "$probe_root" || echo "Could not remove private CI probe tree" >&2
    fi
    if [[ -n "$temporary_tag" ]]; then
        docker image rm --no-prune "$temporary_tag" >/dev/null || echo "Could not remove CI tag $temporary_tag" >&2
    fi
    if (( status != 0 && fail == 0 )); then
        results+=("qualification fail 0")
        fail=1
    fi
    {
        printf '{\n'
        printf '  "git_sha": "%s",\n' "$sha"
        printf '  "git_tree": "%s",\n' "$tree"
        printf '  "checked_at": "%s",\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
        printf '  "state_dir": %s,\n' "$(json_string "$state")"
        printf '  "runtime": %s,\n' "$(json_string "$rust_bin")"
        printf '  "passed": %s,\n' "$pass"
        printf '  "failed": %s,\n' "$fail"
        printf '  "skipped": %s,\n' "$skip"
        printf '  "total_seconds": %s,\n' "$SECONDS"
        printf '  "checks": {'
        local first=1 entry name status
        for entry in "${results[@]}"; do
            name="${entry%% *}"; status="${entry#* }"; status="${status%% *}"
            if (( first )); then first=0; else printf ','; fi
            printf '"%s": "%s"' "$name" "$status"
        done
        printf '}'
        if [[ -n "$worker_image" ]]; then
            printf ',\n  "image_id": "%s"' "$worker_image"
        fi
        printf '\n}\n'
    } > "$pending"
    mv -f -- "$pending" "$receipt"
    echo "== qualification receipt: $receipt =="
    echo "== $pass passed, $fail failed, $skip skipped @ $sha (check logs: $logs) =="
}

require_clean() {
    local changes
    changes="$(git status --porcelain --untracked-files=normal --ignore-submodules=none)" || return
    if [[ -n "$changes" || "$(git rev-parse --verify HEAD)" != "$sha" ]]; then
        echo "Qualification requires an unchanged clean checkout of $sha" >&2
        return 1
    fi
}

compose_image() {
    MCP_LAB_GIT_SHA="$sha" docker compose config --format json | jq -r '.services.mcp.image'
}

if [[ -L "$receipt" || ( -e "$receipt" && ( ! -f "$receipt" || ! -w "$receipt" ) ) ]]; then
    echo "Expected a writable regular receipt path: $receipt" >&2
    exit 1
fi
pending="$(mktemp "$receipt.tmp.XXXXXXXX")"
worker_image=""
temporary_tag=""
probe_root=""
trap write_receipt EXIT
if [[ "$mode" == --qualify || "$mode" == --all ]]; then
    [[ "${2:-}" == "$sha" ]] || { echo "Qualification HEAD changed" >&2; exit 1; }
    require_clean
fi
if [[ "$mode" == --all && -n "$skipped" ]]; then
    echo "Use checks-fast for partial checks; all cannot skip checks" >&2
    exit 2
fi

# Resolve the exact Cargo artifact before invoking any runtime probes. A build
# failure must never fall back to an old installed or debug executable.
rust_bin="$(cargo build --release --frozen --manifest-path experiments/core-rs/Cargo.toml \
    --bin mcp-lab-core-spike --message-format=json-render-diagnostics |
    jq -ers 'map(select(.reason == "compiler-artifact" and
        .target.name == "mcp-lab-core-spike" and .executable != null)) |
        if length == 1 then .[0].executable else error("Expected one Rust Core executable") end')"
if [[ ! -f "$rust_bin" || ! -x "$rust_bin" ]]; then
    echo "Cargo did not produce an executable Rust Core: $rust_bin" >&2
    exit 1
fi
export MCP_LAB_STDIO_COMMAND="$rust_bin"
export MCP_LAB_BIN="$(dirname -- "$rust_bin")"

echo "== MCP Lab CI checks @ $sha (tree $tree, state: $state) =="

# Phase 1 — static checks and the Rust unit suite, before any component is
# installed so the suite's hermetic "nothing installed" assumption holds.
check "json-manifest"       jq empty versions/components.lock.json
check "compose-config"      docker compose config --quiet
check "rust-runtime-selection" bash scripts/ci/test_runtime_selection.sh
check "compose-lifecycle"   bash -n scripts/compose-update.sh
check "accept-upgrade"      bash -n scripts/ci/accept_upgrade.sh
check "operator-snapshots"  bash scripts/ci/test-operator-snapshots.sh
check "rust-fmt"            cargo fmt --all --manifest-path experiments/core-rs/Cargo.toml -- --check
check "rust-clippy"         cargo clippy --locked --manifest-path experiments/core-rs/Cargo.toml --all-targets -- -D warnings
check "rust-unit-tests"     cargo test --locked --manifest-path experiments/core-rs/Cargo.toml
# Full 89-tool x 3-profile parity matrix against the independent contract.
qualification=(cargo test --locked --manifest-path experiments/core-rs/Cargo.toml --test qualification)
check "parity-matrix" env MCP_LAB_PARITY_REPORT="$logs/parity_matrix.json" \
    "${qualification[@]}" matrix::parity_matrix -- --ignored --exact
# Etap 8 regression guards: mandatory named checks for each production surface.
# Every guard must FAIL the run on regression; none may be silently skipped.
check "broker-ipc-e2e"         cargo test --locked --manifest-path experiments/core-rs/Cargo.toml --test broker_ipc_e2e
check "broker-dispatch-e2e"    cargo test --locked --manifest-path experiments/core-rs/Cargo.toml --test broker_dispatch_e2e
# Continuous queue processing + worker result retrieval over the live registry.
check "queue-and-results"      "${qualification[@]}" live::live_dev_tools_serve_from_registry_and_fail_closed -- --exact
check "sqlite-migration-recovery" cargo test --locked --manifest-path experiments/core-rs/Cargo.toml --test fault_injection_rollback
# All three access profiles over the real stdio transport.
check "access-profiles"        cargo test --locked --manifest-path experiments/core-rs/Cargo.toml --test inventory_stdio
# The regenerated parity matrix must carry no FAIL, no UNIMPLEMENTED and no
# unjustified BLOCKED cell; summary and per-tool flags must agree.
check "parity-matrix-report"   jq -e '
    .tool_count == 89
    and .summary.total == 89
    and .summary.failed == 0
    and ([.tools[] | .passed] | all)
    and ([.tools[] | to_entries[] | select(.value | type == "object")
          | .value.detail.result] | flatten
         | all(. != "FAIL" and . != "UNIMPLEMENTED" and . != "BLOCKED"))
' "$logs/parity_matrix.json"

candidate="mcp-lab:ci-$sha"
if [[ "$mode" == --all ]]; then
    candidate+="-$RANDOM"
    target="$(compose_image)"
    isolated="$(MCP_LAB_IMAGE="$candidate" compose_image)"
    if [[ "$target" == "$candidate" || "$isolated" != "$candidate" ]]; then
        echo "Compose must honour a separate MCP_LAB_IMAGE for qualification" >&2
        exit 1
    fi
    check "docker-build" env MCP_LAB_IMAGE="$candidate" MCP_LAB_GIT_SHA="$sha" \
        docker compose build --build-arg "MCP_LAB_GIT_SHA=$sha" mcp
    temporary_tag="$candidate"
    image_id="$(docker image inspect --format '{{.Id}}' "$candidate")"
    [[ "$image_id" =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "Invalid image ID" >&2; exit 1; }
    worker_image="$image_id"
    check "docker-stamp" docker run --rm --pull=never --network=none --read-only --cap-drop=ALL \
        --security-opt no-new-privileges --entrypoint sh "$worker_image" -c \
        'grep -q "\"git_sha\": \"'"$sha"'\"" /opt/mcp-lab/build.json'
fi
if [[ "$mode" != --all ]]; then
    check "docker-build" docker build -q --build-arg "MCP_LAB_GIT_SHA=$sha" -t "$candidate" .
fi
# Production runtime must stay Python-free: the built image exposes no python.
check "no-python-in-image" docker run --rm --pull=never --network=none --read-only --cap-drop=ALL \
    --security-opt no-new-privileges --entrypoint sh "$candidate" \
    -c '! command -v python3 && ! command -v python'
check "whitespace"          git diff --check

# Phase 2 — bootstrap the pinned Developer Ecosystem when something is missing,
# then resolve the checksum-verified component binaries for the smokes.
# Rust's CLI fixtures must be private and below /tmp. Never install components
# into the checkout or inherit a caller's component store for these checks.
probe_root="$(mktemp -d /tmp/mcp-lab-ci-probes.XXXXXXXX)"
mkdir -m 700 -- "$probe_root/versions" "$probe_root/component-registry"
manifest=versions/components.lock.json
git show "$sha:$manifest" > "$probe_root/$manifest"
cmp -- "$manifest" "$probe_root/$manifest"

component_cli() {
    env -u MCP_LAB_BUNDLED_COMPONENTS_DIR MCP_LAB_ROOT="$probe_root" \
        MCP_LAB_STATE_DIR="$probe_root/component-registry" "$rust_bin" "$@"
}

capture_components() {
    local name="$1" started=$SECONDS stderr rc
    stderr="$(mktemp "$logs/$name.stderr.XXXXXXXX")"
    if bin_json="$(component_cli components list 2>"$stderr")"; then
        cat -- "$stderr" >&2
        rm -f -- "$stderr"
        return 0
    else
        rc=$?
    fi

    results+=("$name fail $((SECONDS - started))")
    fail=$((fail + 1))
    printf 'FAIL %s (exit %s)\n' "$name" "$rc" >&2
    # Prefix lines to keep child output out of GitHub's workflow command channel.
    printf 'stdout (last 4096 bytes):\n' >&2
    printf '%s\n' "$bin_json" | tail -c 4096 | LC_ALL=C tr -d '\000-\010\013-\037\177' | sed 's/^/  | /' >&2 || :
    printf 'stderr (last 4096 bytes):\n' >&2
    tail -c 4096 -- "$stderr" | LC_ALL=C tr -d '\000-\010\013-\037\177' | sed 's/^/  | /' >&2 || :
    rm -f -- "$stderr" || :
    return "$rc"
}

required_components_ready() {
    jq -e --arg prefix "$probe_root/.state/components/" '
        . as $inventory
        | all(["beads", "openspec", "codebase-memory"][];
            . as $id | [$inventory[] | select(.id == $id)]
            | length == 1 and (.[0] | .installed == true and .integrity_verified == true
              and (.binary | type == "string" and startswith($prefix))))
    ' >/dev/null <<< "$bin_json"
}

capture_components components-inventory
if ! required_components_ready; then
    echo "== bootstrapping Developer Ecosystem =="
    component_cli bootstrap
    capture_components components-inventory-after-bootstrap
    if ! required_components_ready; then
        echo "Required components failed isolated inventory verification after bootstrap" >&2
        results+=("components-inventory-after-bootstrap fail 0")
        fail=$((fail + 1))
        exit 1
    fi
fi
echo "== resolving component binaries =="
BEADS_BIN="$(printf '%s' "$bin_json" | jq -r '.[] | select(.id=="beads") | .binary')"
OPENSPEC_BIN="$(printf '%s' "$bin_json" | jq -r '.[] | select(.id=="openspec") | .binary')"
export BEADS_BIN OPENSPEC_BIN

# Phase 3 — seed closed, synthetic read-only inputs. Component inventory keeps
# its own empty registry so activation lookup cannot mutate these databases.
(
    umask 077
    if ! command -v sqlite3 >/dev/null 2>&1; then
        echo "Rust CI probes require sqlite3 to create private schema-12 fixtures" >&2
        exit 1
    fi
    mkdir -m 700 -- "$probe_root/registry"
    : > "$probe_root/registry.maintenance.lock"
    for database in "$probe_root/workspace-snapshot.sqlite3" "$probe_root/registry/state.sqlite3"; do
        sqlite3 -batch -bail "$database" <<'SQL'
PRAGMA user_version=12;
CREATE TABLE workspaces(id TEXT PRIMARY KEY, name TEXT NOT NULL,
    name_key TEXT NOT NULL, root_path TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE workflow_runs(status TEXT NOT NULL);
SQL
    done
)
check "rust-status"          env MCP_LAB_ROOT="$probe_root" MCP_LAB_STATE_DIR="$probe_root/registry" "$rust_bin" status
check "rust-doctor"          env MCP_LAB_ROOT="$probe_root" MCP_LAB_STATE_DIR="$probe_root/registry" "$rust_bin" doctor
check "rust-workspace-list"  env MCP_LAB_ROOT="$probe_root" MCP_LAB_STATE_DIR="$probe_root/registry" "$rust_bin" workspace list
check "rust-components-list" component_cli components list

# Phase 4 — integration smokes against the bootstrapped ecosystem.
check "openspec-validate"   "$OPENSPEC_BIN" validate --all --strict --json --no-interactive
check "openspec-archived"   "$OPENSPEC_BIN" validate --archived --strict --json --no-interactive
check "beads-lifecycle"     bash scripts/ci/smoke_beads.sh
checked_cli_dir="$(cd -- "$(dirname -- "$rust_bin")" && pwd -P)"
check "beads-bootstrap"     env -u MCP_LAB_BUNDLED_COMPONENTS_DIR \
    MCP_LAB_BIN="$checked_cli_dir" MCP_LAB_COMPONENTS_ROOT="$probe_root" \
    MCP_LAB_STATE_DIR="$probe_root/component-registry" bash scripts/ci/smoke_beads_bootstrap.sh
# Native Beads task/lease end-to-end qualification against the real pinned bd.
# Detect unsupported runners explicitly. Never turn a failing owner RPC into a skip.
if [[ -z "${BEADS_BIN:-}" ]] || ! /usr/bin/bwrap --help 2>&1 | grep -- '--tmp-overlay' >/dev/null ||
   ! /usr/bin/unshare --user --map-current-user --net -- /usr/bin/true; then
    echo "SKIP native-beads-e2e (requires pinned bd, bubblewrap overlay and user/network namespaces)"
    results+=("native-beads-e2e skip 0")
    skip=$((skip + 1))
    if [[ "$mode" == --all ]]; then exit 1; fi
else
    check "native-beads-e2e" env MCP_LAB_TEST_BD="$BEADS_BIN" \
        "${qualification[@]}" beads:: -- --ignored --test-threads=1
fi
check "gitleaks" gitleaks git --log-opts=HEAD --redact --exit-code 1 --no-banner "$root"

if [[ "$mode" == --qualify || "$mode" == --all ]]; then
    require_clean
fi
if [[ "$mode" == --all ]]; then
    current="$(compose_image)"
    [[ "$current" == "$target" ]] || { echo "Compose target changed" >&2; exit 1; }
    check "docker-tag" docker image tag "$worker_image" "$target"
fi
[ "$fail" -eq 0 ]