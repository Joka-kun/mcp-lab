#!/usr/bin/env bash
# Exercises the host coordinator against a prebuilt distribution on a Docker host.
set -euo pipefail

: "${MCP_LAB_WORKER_IMAGE:?set to the candidate image tag}"
: "${BEADS_BIN:?set to the checksum-verified bd executable from that image}"
: "${MCP_LAB_BUNDLED_COMPONENTS_DIR:?set to the component directory copied from the candidate image}"
source_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
root="$(mktemp -d)"
trap 'rm -rf -- "$root"' EXIT
export PYTHONPATH="$source_root/src" PYTHONDONTWRITEBYTECODE=1
export MCP_LAB_STATE_DIR="$root/state" CI=true BD_DISABLE_METRICS=1
# This host acceptance fixture drives real Docker workers directly: select
# the explicit local development execution mode (hardened deployments run
# through the Host Execution Broker instead).
export MCP_LAB_EXECUTION_MODE=direct
cli() { python3 -m mcp_lab.cli --root "$source_root" "$@"; }
field() { python3 -c 'import json,sys; print(json.load(sys.stdin)[sys.argv[1]])' "$1"; }

repo="$root/local"
git init -q "$repo"
git -C "$repo" config user.name "MCP Lab fixture"
git -C "$repo" config user.email "fixture@example.invalid"
printf 'before\n' > "$repo/value"
mkdir -p "$repo/openspec/changes"
cp "$source_root/openspec/config.yaml" "$repo/openspec/"
# The change is archived; the fixture keeps the pre-archive name the execution
# path and the validation step reference.
cp -R "$source_root/openspec/changes/archive/2026-12-06-recover-local-runs" "$repo/openspec/changes/recover-local-runs"
cat > "$repo/executor" <<'PY'
#!/usr/local/bin/python
import os
from pathlib import Path
assert "fixture change" in Path(os.environ["MCP_LAB_REQUEST_FILE"]).read_text()
print("""diff --git a/value b/value
--- a/value
+++ b/value
@@ -1 +1 @@
-before
+after""")
PY
cat > "$repo/check.py" <<'PY'
import os
import time
from pathlib import Path

assert Path("value").read_text() == "after\n"
assert len(Path("/proc/net/route").read_text().splitlines()) == 1
assert not Path("/var/run/docker.sock").exists()
assert Path(".git/objects/info/alternates").read_text().strip() == "/source/.git/objects"
start = time.monotonic()
time.sleep(3)
peak = Path("/sys/fs/cgroup/memory.peak")
print(start, time.monotonic(), peak.read_text().strip() if peak.exists() else 0)
PY
cat > "$repo/reviewer" <<'PY'
#!/usr/local/bin/python
import json
from pathlib import Path
assert Path("value").read_text() == "after\n"
print(json.dumps({"decision": "approved", "summary": "fixture verification passed"}))
PY
chmod +x "$repo/executor" "$repo/reviewer"
git -C "$repo" add .
git -C "$repo" commit -qm base
hybrid="$root/hybrid"
git clone -q "$repo" "$hybrid"
git -C "$hybrid" remote remove origin
git -C "$hybrid" config user.name "MCP Lab fixture"
git -C "$hybrid" config user.email "fixture@example.invalid"

task_for() (
    cd "$1"
    "$BEADS_BIN" init --skip-agents --skip-hooks --non-interactive --prefix fixture >&2
    "$BEADS_BIN" create "fixture change" -p 1 --silent
)
queue() {
    cli workflow start --project-id "$1" --beads-task "$2" --from-beads \
        --spec-change recover-local-runs --worker-image "$MCP_LAB_WORKER_IMAGE" --queue \
        --executor /tmp/work/executor --check /usr/local/bin/python check.py | field id
}
local_task="$(task_for "$repo")"
hybrid_task="$(task_for "$hybrid")"
# Mark only the Beads operational receipt as local fixture state. Beads may
# rewrite it during recovery, so keep it out of the verified source tree.
printf '/dolt-backup.json\n/dolt-backup-state.json\n' >> "$repo/.beads/.gitignore"
git -C "$repo" rm --cached --ignore-unmatch -- .beads/dolt-backup.json .beads/dolt-backup-state.json
git -C "$repo" add .beads/.gitignore
git -C "$repo" commit -qm "ignore the local backup receipt"
mkdir -m 700 "$root/beads-backup"
(
    cd "$repo"
    "$BEADS_BIN" backup init "$root/beads-backup"
    "$BEADS_BIN" backup sync
)
for checkout in "$repo" "$hybrid"; do
    status="$(git -C "$checkout" status --porcelain)"
    if [[ -n "$status" ]]; then
        printf '%s: %s\n' "$(basename "$checkout")" "$status" >&2
        exit 1
    fi
    git -C "$checkout" rev-parse HEAD > "$root/$(basename "$checkout").head"
done
accept_repository="${MCP_LAB_ACCEPT_GITHUB_REPOSITORY:-example/mcp-lab}"
git -C "$hybrid" remote add origin "https://github.com/$accept_repository.git"
local_id="$(cli project attach local --path "$repo" | field id)"
hybrid_id="$(cli project attach hybrid --path "$hybrid" --repo "$accept_repository" | field id)"
for id in "$local_id" "$hybrid_id"; do
    workspace="$(cli project show "$id" | field workspace_id)"
    cli openspec validate recover-local-runs --workspace-id "$workspace" >/dev/null
done
if [[ "${MCP_LAB_ACCEPT_GITHUB_READ:-0}" == 1 ]]; then
    : "${MCP_LAB_ACCEPT_GITHUB_REPOSITORY:?set a trusted repository for the GitHub read smoke}"
    cli project github "$hybrid_id" --section repository >/dev/null
    echo "PASS: authenticated read-only GitHub repository inspection"
fi
first="$(queue "$local_id" "$local_task")"
second="$(queue "$hybrid_id" "$hybrid_task")"
test "$(queue "$local_id" "$local_task")" = "$first"

# Abruptly stop an in-flight attempt before verification, with no background
# Docker process left behind at this fault injection point.
set +e
python3 - <<'PY'
import os
import signal
from unittest.mock import patch
from mcp_lab.orchestrator import work_queue

def interrupt(*args):
    os.kill(os.getpid(), signal.SIGKILL)

with patch("mcp_lab.orchestrator._verify", side_effect=interrupt):
    work_queue(once=True)
raise AssertionError("fault injection was not reached")
PY
code=$?
set -e
test "$code" = 137
cli workflow status "$first" > "$root/interrupted.json"
cli workflow status "$second" > "$root/second-after-kill.json"
# The kill lands on whichever verify is entered first: that run persists as
# running, no run can be verified yet, and the other is queued or mid-worker.
first_status="$(field status < "$root/interrupted.json")"
second_status="$(field status < "$root/second-after-kill.json")"
test "$first_status" != verified
test "$second_status" != verified
if [[ "$first_status" == running || "$second_status" == running ]]; then
    :
else
    echo "no run persisted as running across the fault-injection kill" >&2
    exit 1
fi

# The coordinator and all CLI writers are stopped here.
workspace="$(cli project show "$local_id" | field workspace_id)"
if cli backup create "$root/backup" --sync-beads "$workspace" "$root/beads-backup" >/dev/null 2>&1; then
    echo "backup accepted without independent writer confirmation" >&2
    exit 1
fi
mkdir -m 700 "$root/wrong-backup"
if cli backup create "$root/backup" --sync-beads "$workspace" "$root/wrong-backup" --beads-quiesced >/dev/null 2>&1; then
    echo "backup accepted a mismatched native destination" >&2
    exit 1
fi
test ! -e "$root/backup"
cli backup create "$root/backup" --sync-beads "$workspace" "$root/beads-backup" --beads-quiesced >/dev/null
cli backup verify "$root/backup" >/dev/null
(
    cd "$repo"
    "$BEADS_BIN" close "$local_task" --reason "simulate a later state"
)
other_workspace="$(cli project show "$hybrid_id" | field workspace_id)"
if cli backup restore-beads "$root/backup" --workspace-id "$other_workspace" --beads-quiesced >/dev/null 2>&1; then
    echo "backup restored to the wrong workspace" >&2
    exit 1
fi
cli backup restore-beads "$root/backup" --workspace-id "$workspace" --beads-quiesced
mv "$MCP_LAB_STATE_DIR" "$root/previous"
artifact="$root/backup/state/runs/$first/request.txt"
cp -p "$artifact" "$root/original-request"
printf '\ncorrupted\n' >> "$artifact"
if cli backup restore "$root/backup" >"$root/restore.out" 2>"$root/restore.err"; then
    echo "corrupted backup was accepted" >&2
    exit 1
fi
grep -q 'file checksums do not match' "$root/restore.err"
test ! -e "$MCP_LAB_STATE_DIR"
mv "$root/original-request" "$artifact"
cli backup restore "$root/backup" >/dev/null
cli workflow worker --jobs 2 --once
cli workflow review "$first" --reviewer /tmp/work/reviewer > "$root/first.json"
cli workflow review "$second" --reviewer /tmp/work/reviewer > "$root/second.json"
# Model a lost response after Beads commits but before SQLite stores its receipt.
python3 - "$first" <<'PYFIX'
import sys
from unittest.mock import patch
from mcp_lab.beads import complete_run
from mcp_lab.orchestrator import get_run

with patch("mcp_lab.orchestrator._save", side_effect=RuntimeError("simulated lost response")):
    try:
        complete_run(sys.argv[1])
    except RuntimeError as error:
        assert str(error) == "simulated lost response"
    else:
        raise AssertionError("fault injection was not reached")
assert "beads_outcome" not in get_run(sys.argv[1])
PYFIX
cli workflow complete-task "$first" > "$root/completed.json"
cli workflow complete-task "$first" > "$root/completed-again.json"
cmp "$root/completed.json" "$root/completed-again.json"
(
    cd "$repo"
    "$BEADS_BIN" show "$local_task" --json --brief-deps | python3 -c 'import json,sys; task=json.load(sys.stdin)[0]; assert task["status"]=="closed" and "MCP Lab run " in task["close_reason"]'
)
(
    cd "$repo"
    "$BEADS_BIN" reopen "$local_task"
)
if cli workflow complete-task "$first" > "$root/reopened.json" 2> "$root/reopened.err"; then
    echo "reopened task was closed again" >&2
    exit 1
fi
grep -q "reopened after the recorded outcome" "$root/reopened.err"
(
    cd "$repo"
    "$BEADS_BIN" show "$local_task" --json --brief-deps | python3 -c 'import json,sys; assert json.load(sys.stdin)[0]["status"] != "closed"'
)
echo "PASS: Beads outcome recovered after a lost response; a reopened task remained open"

python3 - "$root" "$local_task" "$hybrid_task" <<'PY'
import json
from pathlib import Path
import sys

root = Path(sys.argv[1])
windows = []
interrupted_seen = 0
for name, task in (
    ("first", sys.argv[2]),
    ("second", sys.argv[3]),
):
    run = json.loads((root / (name + ".json")).read_text())
    assert run["beads_task"] == task and run["spec_change"] == "recover-local-runs", run
    statuses = [attempt["status"] for attempt in run["attempts"]]
    assert statuses[-1] == "verified", run
    if "interrupted" in statuses:
        interrupted_seen += 1
    attempt = run["attempts"][-1]
    assert run["review"]["decision"] == "approved", run
    assert run["review"]["verified_tree"] == attempt["verified_tree"], run
    windows.append(tuple(float(value) for value in (Path(attempt["directory"]) / "check.stdout.txt").read_text().split()))
# The kill lands on whichever verify is entered first, so the interrupted
# run is not statically known; both final windows come from the recovery
# pass and must overlap.
assert interrupted_seen >= 1, "the fault injection did not interrupt an in-flight attempt"
assert max(window[0] for window in windows) < min(window[1] for window in windows), windows
print("PASS: parallel isolated checks overlapped; peak bytes per container:", *(int(w[2]) for w in windows))
PY
for checkout in "$repo" "$hybrid"; do
    test "$(cat "$checkout/value")" = before
    git -C "$checkout" status --porcelain > "$root/$(basename "$checkout").status"
    if [[ -s "$root/$(basename "$checkout").status" ]]; then
        cat "$root/$(basename "$checkout").status" >&2
        exit 1
    fi
    test "$(git -C "$checkout" rev-parse HEAD)" = "$(cat "$root/$(basename "$checkout").head")"
done

# Roll back to the untouched state at its original path and check the receipt.
mv "$MCP_LAB_STATE_DIR" "$root/verified"
mv "$root/previous" "$MCP_LAB_STATE_DIR"
cli workflow status "$first" > "$root/rolled-back.json"
cmp "$root/interrupted.json" "$root/rolled-back.json"
echo "PASS: Local and Hybrid Beads → OpenSpec → Docker → review; backup restored, interrupted run recovered, rollback verified"
