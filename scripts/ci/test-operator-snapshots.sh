#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
tmp=$(mktemp -d)
trap 'if [[ -n "${writer:-}" ]]; then kill "$writer" 2>/dev/null || true; fi; rm -rf "$tmp"' EXIT
export MCP_LAB_STATE_DIR="$tmp/registry"
mkdir -m 700 "$MCP_LAB_STATE_DIR" "$tmp/broker"
printf original > "$MCP_LAB_STATE_DIR/state.sqlite3"
python3 - "$tmp" <<'PYWAL' &
import pathlib, sqlite3, sys, time
root = pathlib.Path(sys.argv[1])
db = sqlite3.connect(root / "broker/broker.sqlite3")
db.execute("PRAGMA journal_mode=WAL")
db.execute("CREATE TABLE sample (value TEXT)")
db.execute("INSERT INTO sample VALUES ('original')")
db.commit()
(root / "ready").touch()
for _ in range(600):
    if (root / "done").exists():
        break
    time.sleep(0.1)
db.close()
PYWAL
writer=$!
for _ in {1..100}; do [[ -e "$tmp/ready" ]] && break; sleep 0.1; done
test -e "$tmp/ready"
test -s "$tmp/broker/broker.sqlite3-wal"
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
touch "$tmp/done"
wait "$writer"
writer=
test "$(sqlite3 "$bb/broker.sqlite3" 'SELECT value FROM sample;')" = original
printf candidate > "$tmp/broker/broker.sqlite3"
sh "$root/scripts/broker-snapshot.sh" restore "$bb" 20261219T000000Z
test "$(sqlite3 "$tmp/broker/broker.sqlite3" 'SELECT value FROM sample;')" = original
printf corrupt >> "$bb/broker.sqlite3"
if sh "$root/scripts/broker-snapshot.sh" restore "$bb" 20261219T000000Z 2>/dev/null; then exit 1; fi
echo 'PASS: operator snapshots'
