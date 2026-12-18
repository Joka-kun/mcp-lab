#!/usr/bin/env bash
set -euo pipefail
umask 077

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
  jq -e --arg expected "$expected" --arg forbidden "$forbidden" '
    (if type == "array" then .
     else first((.issues, .items, .results) | select(type == "array")) end)
    | map(objects | .id)
    | index($expected) != null and ($forbidden == "" or index($forbidden) == null)
  ' <<<"$json" >/dev/null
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

  # Qualify the pinned upstream ownership primitive before replacing any
  # first-party claim/lease implementation. All actors use this same store.
  contended="$("$BEADS_BIN" create "Native claim contention fixture" -p 1 --silent)"
  test -n "$contended"
  pids=()
  for actor in mcp-claim-a mcp-claim-b mcp-claim-c mcp-claim-d; do
    (
      if "$BEADS_BIN" --actor "$actor" update "$contended" --claim --json > "$root/$actor.out" 2> "$root/$actor.err"; then
        printf '%s\n' "$actor" > "$root/$actor.winner"
      fi
    ) &
    pids+=("$!")
  done
  for pid in "${pids[@]}"; do
    wait "$pid"
  done
  shopt -s nullglob
  winners=("$root"/mcp-claim-*.winner)
  if (( ${#winners[@]} != 1 )); then
    printf 'Expected exactly one native claim winner; found %s\n' "${#winners[@]}" >&2
    cat "$root"/mcp-claim-*.err >&2
    exit 1
  fi
  winner="$(cat "${winners[0]}")"
  shopt -u nullglob
  "$BEADS_BIN" show "$contended" --json | jq -e --arg actor "$winner" '
    (if type == "array" then .[0] else . end)
    | .status == "in_progress" and .assignee == $actor
  ' >/dev/null
  "$BEADS_BIN" --actor "$winner" update "$contended" --claim --json > /dev/null
  "$BEADS_BIN" --actor "$winner" heartbeat "$contended" --json > /dev/null
  for actor in mcp-claim-a mcp-claim-b mcp-claim-c mcp-claim-d; do
    if [[ "$actor" == "$winner" ]]; then continue; fi
    if "$BEADS_BIN" --actor "$actor" update "$contended" --claim --json > /dev/null 2>&1; then
      echo "A non-owner was able to claim the live issue" >&2
      exit 1
    fi
    if "$BEADS_BIN" --actor "$actor" heartbeat "$contended" --json > /dev/null 2>&1; then
      echo "A non-owner was able to refresh the live issue" >&2
      exit 1
    fi
  done
  # A scoped reaper must not release an active lease.
  "$BEADS_BIN" reclaim --id "$contended" --older-than 0s --json | jq -e '.count == 0' >/dev/null
  old_owner="$winner"
  new_owner=mcp-claim-next
  # The guard is atomic; use distinct actor identities for distinct attempts.
  "$BEADS_BIN" --actor "$old_owner" update "$contended" --if-assignee "$old_owner" --if-status in_progress --assignee "" --status open --json > /dev/null
  "$BEADS_BIN" --actor "$new_owner" update "$contended" --claim --json > /dev/null
  rc=0
  "$BEADS_BIN" --actor "$old_owner" update "$contended" --if-assignee "$old_owner" --if-status in_progress --status open --json > "$root/stale-update.json" 2> "$root/stale-update.err" || rc=$?
  test "$rc" -eq 13
  if "$BEADS_BIN" --actor "$old_owner" heartbeat "$contended" --json > /dev/null 2>&1; then
    echo "Old owner refreshed a transferred claim" >&2
    exit 1
  fi
  "$BEADS_BIN" show "$contended" --json | jq -e --arg actor "$new_owner" '
    (if type == "array" then .[0] else . end)
    | .status == "in_progress" and .assignee == $actor
  ' >/dev/null
  "$BEADS_BIN" --actor "$new_owner" heartbeat "$contended" --json > /dev/null
  "$BEADS_BIN" --actor "$new_owner" close "$contended" --reason "Native claim qualification fixture complete"

  # Ownership sweep at the mission's executor scales: each round creates
  # a fresh task and races N independent actors for it. Exactly one actor
  # may obtain ownership; a non-owner cannot refresh an owned task.
  for actors in 2 8 16 32; do
    swept="$("$BEADS_BIN" create "Native claim sweep ${actors}x" -p 1 --silent)"
    pids=()
    for ((index = 1; index <= actors; index++)); do
      (
        if "$BEADS_BIN" --actor "mcp-sweep-${actors}-${index}" update "$swept" --claim --json \
          > "$root/sweep-${actors}-${index}.out" 2> "$root/sweep-${actors}-${index}.err"; then
          printf '%s\n' "mcp-sweep-${actors}-${index}" > "$root/sweep-${actors}-${index}.winner"
        fi
      ) &
      pids+=("$!")
    done
    for pid in "${pids[@]}"; do
      wait "$pid"
    done
    shopt -s nullglob
    winners=("$root"/sweep-"${actors}"-*.winner)
    shopt -u nullglob
    if (( ${#winners[@]} != 1 )); then
      printf 'Expected exactly one winner in the %sx sweep; found %s\n' "$actors" "${#winners[@]}" >&2
      cat "$root"/sweep-"${actors}"-*.err >&2 || true
      exit 1
    fi
    sweep_winner="$(cat "${winners[0]}")"
    "$BEADS_BIN" show "$swept" --json | jq -e --arg actor "$sweep_winner" '
    (if type == "array" then .[0] else . end)
    | .status == "in_progress" and .assignee == $actor
  ' >/dev/null
    if "$BEADS_BIN" --actor "mcp-sweep-probe-${actors}" heartbeat "$swept" --json > /dev/null 2>&1; then
      echo "sweep ${actors}x: a non-owner refreshed the owned task" >&2
      exit 1
    fi
    "$BEADS_BIN" --actor "$sweep_winner" close "$swept" --reason "Native claim sweep ${actors}x complete"
    echo "sweep ${actors}x: exactly one owner among ${actors} concurrent claimants"
  done

  # Optional real-time expiry check. The pinned upstream default is five minutes.
  # Never accelerate this by editing the database or the host clock.
  if [[ "${MCP_LAB_TEST_NATIVE_LEASE_EXPIRY:-0}" == 1 ]]; then
    abandoned="$("$BEADS_BIN" create "Native lease expiry fixture" -p 1 --silent)"
    "$BEADS_BIN" --actor mcp-abandoned update "$abandoned" --claim --json > /dev/null
    sleep 310
    "$BEADS_BIN" reclaim --id "$abandoned" --older-than 0s --json | jq -e --arg id "$abandoned" '
      .count == 1 and .reclaimed[0].id == $id
    ' >/dev/null
    "$BEADS_BIN" --actor mcp-recovered update "$abandoned" --claim --json > /dev/null
    if "$BEADS_BIN" --actor mcp-abandoned heartbeat "$abandoned" --json > /dev/null 2>&1; then
      echo "Abandoned owner refreshed a reclaimed task" >&2
      exit 1
    fi
    "$BEADS_BIN" --actor mcp-recovered close "$abandoned" --reason "Native lease recovery fixture complete"
  fi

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

sync_remote="$root/sync-origin.git"
sync_writer="$root/sync-writer"
sync_reader="$root/sync-reader"
git init --bare -q --initial-branch=main "$sync_remote"
git init -q -b main "$sync_writer"
git -C "$sync_writer" config user.name "MCP Lab Sync Fixture"
git -C "$sync_writer" config user.email "sync@example.invalid"
printf 'sync fixture\n' > "$sync_writer/README.md"
git -C "$sync_writer" add README.md
git -C "$sync_writer" commit -qm "Initialize sync fixture"
git -C "$sync_writer" remote add origin "$sync_remote"
git -C "$sync_writer" push -q -u origin main

(
  cd "$sync_writer"
  "$BEADS_BIN" init --skip-agents --skip-hooks --non-interactive --prefix sync
  created="$($BEADS_BIN create "Dolt remote roundtrip" -p 1 --silent)"
  test -n "$created"
  printf '%s\n' "$created" > "$root/sync-id"
  "$BEADS_BIN" dolt remote list | grep -Fq "$sync_remote"
  "$BEADS_BIN" dolt push
  git --git-dir="$sync_remote" show-ref --verify --quiet refs/dolt/data
)

created="$(cat "$root/sync-id")"
git clone -q "$sync_remote" "$sync_reader"
(
  cd "$sync_reader"
  "$BEADS_BIN" bootstrap
  bootstrapped="$($BEADS_BIN show "$created")"
  grep -Fq "Dolt remote roundtrip" <<< "$bootstrapped"

  "$BEADS_BIN" close "$created" --reason "remote sync roundtrip verified"
  "$BEADS_BIN" dolt push
)

(
  cd "$sync_writer"
  "$BEADS_BIN" dolt pull
  updated="$($BEADS_BIN show "$created")"
  grep -Eiq 'closed|done' <<< "$updated"
)

version="$(cd "$workspace" && "$BEADS_BIN" version)"
echo "$version: task/dependency lifecycle, native claim/heartbeat contention (4 actors), 2x/8x/16x/32x ownership sweeps, Dolt backup/restore and local-remote push/bootstrap/pull: PASS"
