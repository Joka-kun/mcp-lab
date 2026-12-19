#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export MCP_LAB_STATE_DIR="$tmp/registry"
mkdir -m 700 "$MCP_LAB_STATE_DIR" "$tmp/broker"
printf original > "$MCP_LAB_STATE_DIR/state.sqlite3"
printf original > "$tmp/broker/broker.sqlite3"
bundle="$tmp/upgrade-backup-20261219T000000Z"
sh "$root/scripts/registry-snapshot.sh" create "$bundle"
sh "$root/scripts/registry-snapshot.sh" verify "$bundle"
printf candidate > "$MCP_LAB_STATE_DIR/state.sqlite3"
sh "$root/scripts/registry-snapshot.sh" restore "$bundle"
test "$(cat "$MCP_LAB_STATE_DIR/state.sqlite3")" = original
test "$(cat "$tmp/registry-candidate-failed-20261219T000000Z/state.sqlite3")" = candidate
mkdir "$MCP_LAB_STATE_DIR/beads"
if sh "$root/scripts/registry-snapshot.sh" restore "$bundle" 2>/dev/null; then exit 1; fi
printf corrupt >> "$bundle/registry.tar"
if sh "$root/scripts/registry-snapshot.sh" verify "$bundle" 2>/dev/null; then exit 1; fi
bb="$tmp/upgrade-backup-20261219T000000Z-broker"
sh "$root/scripts/broker-snapshot.sh" backup "$bb" 20261219T000000Z
printf candidate > "$tmp/broker/broker.sqlite3"
sh "$root/scripts/broker-snapshot.sh" restore "$bb" 20261219T000000Z
test "$(cat "$tmp/broker/broker.sqlite3")" = original
printf corrupt >> "$bb/broker.sqlite3"
if sh "$root/scripts/broker-snapshot.sh" restore "$bb" 20261219T000000Z 2>/dev/null; then exit 1; fi
echo 'PASS: operator snapshots'
