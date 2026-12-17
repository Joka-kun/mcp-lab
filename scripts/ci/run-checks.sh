#!/usr/bin/env bash
# Single source of MCP Lab CI check procedures.
#
# Local mode runs this script directly; GitHub mode (.github/workflows/ci.yml)
# calls the same script so both modes execute identical checks. Hybrid runs
# both. Every result is reported against the exact Git SHA under test and a
# qualification receipt is written binding the result to SHA, tree, config and
# environment.
#
# The script is self-sufficient: it resolves the per-install pinned runtime the
# same way the ./mcp-lab wrapper does, bootstraps the Developer Ecosystem if it
# is not yet installed, resolves the checksum-verified component binaries and
# exports the environment the smoke procedures expect. It never depends on a
# global toolchain or on a GitHub account.
#
# Ordering matters: the unit suite runs before the bootstrap so it observes a
# checkout with no installed components (its hermetic assumption), and the state
# registry is initialized before the MCP smoke so it observes a ready state.
#
# Environment overrides:
#   MCP_LAB_VENV          pinned runtime directory (default: per-install path)
#   MCP_LAB_CI_STATE_DIR  state root for the checks (default: fresh mktemp)
#   MCP_LAB_CI_RECEIPT    qualification receipt path (default: <state>/ci-receipt.json)
#   MCP_LAB_CI_SKIP       space-separated check names to skip (e.g. "docker-build")
#   MCP_LAB_STATE_DIR     state registry used by the checks; defaults to a
#                         fresh run-scoped registry under the run's state
#                         directory, and is honored so CI can run against an
#                         explicitly isolated registry inside a deployed checkout.
set -euo pipefail
trap 'echo "run-checks: command failed at line ${LINENO}: ${BASH_COMMAND}" >&2' ERR

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root"

mode="${1:-checks}"
sha="$(git rev-parse --verify 'HEAD^{commit}')"
tree="$(git rev-parse --verify "$sha^{tree}")"
# Until Rust-only cutover is qualified, both runtimes and their test inputs
# must exist in the exact commit. Do not let a partial Git tree qualify.
require_runtime_tree() {
    local path entry
    for path in \
        src/mcp_lab/server.py src/mcp_lab/cli.py src/mcp_lab/state.py \
        tests/__init__.py pyproject.toml uv.lock \
        experiments/core-rs/Cargo.toml experiments/core-rs/Cargo.lock \
        experiments/core-rs/src/main.rs \
        experiments/worker-rs/Cargo.toml experiments/worker-rs/Cargo.lock \
        experiments/worker-rs/src/lib.rs \
        Dockerfile Dockerfile.worker compose.yaml versions/components.lock.json \
        .github/workflows/ci.yml .github/workflows/core-rs-parity.yml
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
# Every CI run gets a fresh registry: repeat runs in one checkout must be
# comparable and must never inherit operator state. The registry lives under a
# run-scoped directory inside the run's state directory, so a reused
# MCP_LAB_CI_STATE_DIR never carries a previous run's registrations forward.
# MCP_LAB_STATE_DIR overrides it for an explicitly isolated registry.
registry="${MCP_LAB_STATE_DIR:-$state/run-$$.registry/registry}"
mkdir -p "$registry"
chmod 700 "$state" "$registry"
export MCP_LAB_STATE_DIR="$registry"
# Full output of every check is kept here; failures print their tail to stderr.
logs="$state/logs"
mkdir -p "$logs"

# Resolve the per-install runtime the same way the ./mcp-lab wrapper does, then
# put it on PATH so `mcp-lab` and the smoke procedures resolve the pinned build.
venv_dir="${MCP_LAB_VENV:-${XDG_DATA_HOME:-"$HOME/.local/share"}/mcp-lab/venv/$(basename "$root")-$(printf '%s' "$root" | cksum | awk '{print $1}')}"
py="$venv_dir/bin/python"
if [ ! -x "$py" ]; then
    echo "run-checks: pinned runtime not found at $venv_dir; run ./mcp-lab --version first" >&2
    exit 1
fi
export PATH="$venv_dir/bin:$PATH"
export MCP_LAB_STDIO_COMMAND="$venv_dir/bin/mcp-lab"
export GITHUB_WORKSPACE="$root"

# The Rust Core is the single executable surface for smokes that have a native
# equivalent. Resolve it the same way the ./mcp-lab wrapper does.
rust_bin="$root/experiments/core-rs/target/release/mcp-lab-core-spike"
if [ ! -x "$rust_bin" ]; then
    rust_bin="$root/experiments/core-rs/target/debug/mcp-lab-core-spike"
fi
if [ ! -x "$rust_bin" ]; then
    echo "run-checks: Rust Core binary not found; run: cd experiments/core-rs && cargo build --release" >&2
    exit 1
fi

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
    # Stream the check and keep its full output on disk, so a transient failure
    # stays attributable after the run instead of being lost in the console tail.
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
    # Optional checks require an installed executable.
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

# Keep failures attributable even when a precondition or bootstrap aborts the run.
write_receipt() {
    local status=$?
    if [[ -n "$temporary_tag" ]]; then
        docker image rm --no-prune "$temporary_tag" >/dev/null || echo "Could not remove CI tag $temporary_tag" >&2
    fi
    if (( status != 0 && fail == 0 )); then
        results+=("qualification fail 0")
        fail=1
    fi
    "$py" - "$pending" "$sha" "$tree" "$state" "$venv_dir" "$pass" "$fail" "$skip" "$SECONDS" "$worker_image" "${results[@]}" <<'PY'
import json, sys, datetime
path, sha, tree, state, venv, p, f, s, total = sys.argv[1:10]
image = sys.argv[10]
results = sys.argv[11:]
checks = {}
durations = {}
for entry in results:
    name, status, seconds = entry.split(" ", 2)
    checks[name] = status
    durations[name] = int(seconds)
receipt = {
    "git_sha": sha,
    "git_tree": tree,
    "checked_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "state_dir": state,
    "runtime": venv,
    "passed": int(p),
    "failed": int(f),
    "skipped": int(s),
    "total_seconds": int(total),
    "checks": checks,
    "durations_seconds": durations,
}
if image:
    receipt["image_id"] = image
with open(path, "w", encoding="utf-8") as handle:
    json.dump(receipt, handle, indent=2, sort_keys=True)
    handle.write("\n")
PY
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

# Have Compose resolve .env and overlays; never source them or log their contents.
compose_image() {
    MCP_LAB_GIT_SHA="$sha" docker compose config --format json | "$py" -c '
import json, sys
service = json.load(sys.stdin)["services"]["mcp"]
if service["build"].get("tags") or not service["image"] or service["image"].startswith("-"):
    sys.exit("Cannot isolate the configured Compose image")
print(service["image"])
'
}

# Reserve a writable file beside the receipt before any build or tag change.
if [[ -L "$receipt" || ( -e "$receipt" && ( ! -f "$receipt" || ! -w "$receipt" ) ) ]]; then
    echo "Expected a writable regular receipt path: $receipt" >&2
    exit 1
fi
pending="$(mktemp "$receipt.tmp.XXXXXXXX")"
worker_image=""
temporary_tag=""
trap write_receipt EXIT
if [[ "$mode" == --qualify || "$mode" == --all ]]; then
    [[ "${2:-}" == "$sha" ]] || { echo "Qualification HEAD changed" >&2; exit 1; }
    require_clean
fi
if [[ "$mode" == --all && -n "$skipped" ]]; then
    echo "Use checks-fast for partial checks; all cannot skip checks" >&2
    exit 2
fi

echo "== MCP Lab CI checks @ $sha (tree $tree, state: $state) =="

# Phase 1 — static checks and the unit suite, before any component is installed
# so the suite's hermetic "nothing installed" assumption holds.
check "component-pins"      "$py" scripts/validate_components.py
check "compileall"          "$py" -m compileall -q src tests scripts
check "json-manifest"       "$py" -m json.tool versions/components.lock.json
check "dependency-lock"     env UV_PROJECT_ENVIRONMENT="$venv_dir" uv lock --check
check "compose-config"      docker compose config --quiet
check "compose-lifecycle"   bash -n scripts/compose-update.sh
check "accept-upgrade"      bash -n scripts/ci/accept_upgrade.sh

candidate="mcp-lab:ci-$sha"
if [[ "$mode" == --all ]]; then
    # Test the candidate by immutable ID without touching the operator's tag.
    candidate+="-$("$py" -c 'import secrets; print(secrets.token_hex(8))')"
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
        --security-opt no-new-privileges --entrypoint /opt/mcp-lab/.venv/bin/python "$worker_image" -I -c '
import sys
from mcp_lab.build import stamp
if stamp()["git_sha"] != sys.argv[1]:
    sys.exit("Unexpected image build SHA")
' "$sha"
fi
check "unit-and-mcp-tests" env MCP_LAB_CI_WORKER_IMAGE="$worker_image" "$py" -m unittest discover -s tests -t .
if [[ "$mode" != --all ]]; then
    check "docker-build" docker build -q --build-arg "MCP_LAB_GIT_SHA=$sha" -t "$candidate" .
fi
check "whitespace"          git diff --check

# Phase 2 — bootstrap the pinned Developer Ecosystem when something is missing,
# then resolve the checksum-verified component binaries for the smokes.
bin_json="$("$rust_bin" components list)"
if ! printf '%s' "$bin_json" | "$py" -c '
import json, sys
items = {i["id"]: i for i in json.load(sys.stdin)}
sys.exit(0 if all(items.get(c, {}).get("installed") for c in ("beads", "openspec", "codebase-memory")) else 1)
'; then
    echo "== bootstrapping Developer Ecosystem =="
    "$rust_bin" bootstrap
    bin_json="$("$rust_bin" components list)"
fi
echo "== resolving component binaries =="
BEADS_BIN="$(printf '%s' "$bin_json" | "$py" -c 'import json,sys; print([i["binary"] for i in json.load(sys.stdin) if i["id"]=="beads"][0])')"
OPENSPEC_BIN="$(printf '%s' "$bin_json" | "$py" -c 'import json,sys; print([i["binary"] for i in json.load(sys.stdin) if i["id"]=="openspec"][0])')"
CBM_BIN="$(printf '%s' "$bin_json" | "$py" -c 'import json,sys; print([i["binary"] for i in json.load(sys.stdin) if i["id"]=="codebase-memory"][0])')"
export BEADS_BIN OPENSPEC_BIN CBM_BIN

# Phase 3 — initialize the fresh registry so the MCP inventory smoke observes a
# ready state. MCP_LAB_STATE_DIR points at this run's own registry, which is also
# what the smoke's MCP server reads; default_state_dir() would otherwise fall back
# to a pre-existing legacy database on the host.
registry_status=missing
if [ -d "$MCP_LAB_STATE_DIR" ]; then registry_status=present; fi
"$py" -c 'from mcp_lab import state; state.private_state_dir()' > /dev/null || true
echo "Phase 3 state: root=$MCP_LAB_ROOT registry=$MCP_LAB_STATE_DIR ($registry_status)"

# Phase 3.5 — Rust Core smokes for commands with a native equivalent.
check "rust-status"          "$rust_bin" status
check "rust-doctor"          "$rust_bin" doctor
check "rust-workspace-list"  "$rust_bin" workspace list
check "rust-components-list" "$rust_bin" components list

# Phase 4 — integration smokes against the bootstrapped ecosystem.
check "public-metadata" "$py" scripts/check_public_metadata.py
check "mcp-inventory-smoke" "$py" scripts/ci/smoke_mcp_inventory.py
check "openspec-validate"   "$OPENSPEC_BIN" validate --all --strict --json --no-interactive
check "openspec-archived"   "$OPENSPEC_BIN" validate --archived --strict --json --no-interactive
check "openspec-lifecycle"  "$py" scripts/ci/smoke_openspec.py
check "private-metadata"    "$py" scripts/ci/smoke_private_metadata.py
check "beads-lifecycle"     bash scripts/ci/smoke_beads.sh
check "beads-bootstrap"     bash scripts/ci/smoke_beads_bootstrap.sh
check "beads-mcp-integration" env MCP_LAB_TEST_BEADS_BIN="$BEADS_BIN" "$py" \
    -m unittest discover -s tests -t . -p test_integration_beads.py
check "codebase-memory"     "$py" scripts/ci/smoke_codebase_memory.py
maybe "gitleaks" gitleaks git --log-opts=HEAD --redact --exit-code 1 --no-banner "$root"

if [[ "$mode" == --qualify || "$mode" == --all ]]; then
    require_clean
fi
if [[ "$mode" == --all ]]; then
    current="$(compose_image)"
    [[ "$current" == "$target" ]] || { echo "Compose target changed" >&2; exit 1; }
    check "docker-tag" docker image tag "$worker_image" "$target"
fi
[ "$fail" -eq 0 ]
