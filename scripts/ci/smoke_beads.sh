#!/usr/bin/env bash
set -euo pipefail

: "${BEADS_BIN:?BEADS_BIN must point to the checksum-verified bd executable}"

workspace="$(mktemp -d)"
trap 'rm -rf "$workspace"' EXIT

git -C "$workspace" init -q
git -C "$workspace" config user.name "MCP Lab CI"
git -C "$workspace" config user.email "ci@example.invalid"
printf 'preserve-this-file\n' > "$workspace/AGENTS.md"

(
  cd "$workspace"

  "$BEADS_BIN" init --skip-agents --skip-hooks --non-interactive --prefix mcp
  test "$(cat AGENTS.md)" = "preserve-this-file"

  blocker="$("$BEADS_BIN" create "CI dependency blocker" -p 1 --silent)"
  dependent="$("$BEADS_BIN" create "CI dependency consumer" -p 2 --silent)"
  test -n "$blocker"
  test -n "$dependent"

  "$BEADS_BIN" dep add "$dependent" "$blocker"

  ready_before="$("$BEADS_BIN" list --ready --json --flat --limit 0)"
  python - "$ready_before" "$blocker" "$dependent" <<'PY'
import json
import sys

payload = json.loads(sys.argv[1])
if isinstance(payload, dict):
    for key in ("issues", "items", "results"):
        if isinstance(payload.get(key), list):
            payload = payload[key]
            break
if not isinstance(payload, list):
    raise SystemExit(f"unexpected bd list JSON shape: {type(payload).__name__}")
ids = {item.get("id") for item in payload if isinstance(item, dict)}
blocker, dependent = sys.argv[2], sys.argv[3]
assert blocker in ids, f"blocker should be ready: {ids}"
assert dependent not in ids, f"dependent must remain blocked: {ids}"
PY

  "$BEADS_BIN" close "$blocker" --reason "CI dependency gate passed"

  ready_after="$("$BEADS_BIN" list --ready --json --flat --limit 0)"
  python - "$ready_after" "$dependent" <<'PY'
import json
import sys

payload = json.loads(sys.argv[1])
if isinstance(payload, dict):
    for key in ("issues", "items", "results"):
        if isinstance(payload.get(key), list):
            payload = payload[key]
            break
if not isinstance(payload, list):
    raise SystemExit(f"unexpected bd list JSON shape: {type(payload).__name__}")
ids = {item.get("id") for item in payload if isinstance(item, dict)}
dependent = sys.argv[2]
assert dependent in ids, f"closing blocker should make dependent ready: {ids}"
PY

  "$BEADS_BIN" update "$dependent" --claim
  "$BEADS_BIN" close "$dependent" --reason "CI smoke test completed"
  "$BEADS_BIN" list --all --json --flat --limit 0 > /dev/null
)
