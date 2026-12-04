#!/usr/bin/env bash
set -euo pipefail

: "${BEADS_BIN:?BEADS_BIN must point to the checksum-verified bd executable}"

root="$(mktemp -d)"
trap 'rm -rf "$root"' EXIT
workspace="$root/source"
restore_workspace="$root/restore"
backup="$root/backup"
mkdir -p "$workspace" "$restore_workspace" "$backup" "$root/home"
export HOME="$root/home"
export GIT_CONFIG_GLOBAL="$root/gitconfig"
export GIT_CONFIG_NOSYSTEM=1
export CI=true
export BD_DISABLE_METRICS=1
touch "$GIT_CONFIG_GLOBAL"

init_workspace() {
  local directory="$1"
  git -C "$directory" init -q
  git -C "$directory" config user.name "MCP Lab CI"
  git -C "$directory" config user.email "ci@example.invalid"
  printf 'preserve-this-file\n' > "$directory/AGENTS.md"
}

assert_ready() {
  local json="$1"
  local expected="$2"
  local forbidden="${3:-}"
  python - "$json" "$expected" "$forbidden" <<'PY'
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
expected, forbidden = sys.argv[2], sys.argv[3]
assert expected in ids, f"expected ready issue {expected}, found {ids}"
if forbidden:
    assert forbidden not in ids, f"issue {forbidden} must not be ready: {ids}"
PY
}

init_workspace "$workspace"

(
  cd "$workspace"

  "$BEADS_BIN" init --skip-agents --skip-hooks --non-interactive --prefix mcp
  test "$(cat AGENTS.md)" = "preserve-this-file"

  blocker="$("$BEADS_BIN" create "CI dependency blocker" -p 1 --silent)"
  dependent="$("$BEADS_BIN" create "CI dependency consumer" -p 2 --silent)"
  test -n "$blocker"
  test -n "$dependent"
  printf '%s\n' "$dependent" > "$root/dependent-id"

  "$BEADS_BIN" dep add "$dependent" "$blocker"
  ready_before="$("$BEADS_BIN" list --ready --json --flat --limit 0)"
  assert_ready "$ready_before" "$blocker" "$dependent"

  "$BEADS_BIN" close "$blocker" --reason "CI dependency gate passed"
  ready_after="$("$BEADS_BIN" list --ready --json --flat --limit 0)"
  assert_ready "$ready_after" "$dependent"

  "$BEADS_BIN" backup init "$backup"
  "$BEADS_BIN" backup sync
  test -n "$(find "$backup" -mindepth 1 -print -quit)"
)

dependent="$(cat "$root/dependent-id")"
init_workspace "$restore_workspace"

(
  cd "$restore_workspace"

  "$BEADS_BIN" init --skip-agents --skip-hooks --non-interactive --prefix mcp-restore
  test "$(cat AGENTS.md)" = "preserve-this-file"

  "$BEADS_BIN" backup restore "$backup" --force
  restored="$("$BEADS_BIN" show "$dependent")"
  grep -Fq "CI dependency consumer" <<< "$restored"

  ready_restored="$("$BEADS_BIN" list --ready --json --flat --limit 0)"
  assert_ready "$ready_restored" "$dependent"

  "$BEADS_BIN" update "$dependent" --claim
  "$BEADS_BIN" close "$dependent" --reason "restored task completed in CI"
  "$BEADS_BIN" list --all --json --flat --limit 0 > /dev/null
)

echo "Beads v1.3.4 task/dependency lifecycle and Dolt backup/restore: PASS"
