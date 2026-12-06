#!/usr/bin/env bash
# Initialize the repository's pinned Beads configuration and seed backlog.
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
cd "$root"
test "$(git rev-parse --show-toplevel)" = "$root"
if test -L .beads; then
    echo "Use the repository's own .beads directory." >&2
    exit 1
fi
if test -n "$(git status --porcelain --untracked-files=all -- .beads)"; then
    echo "Resolve tracked or untracked changes in .beads before setup." >&2
    exit 1
fi
head=$(git rev-parse HEAD)
tracked_before=$(git diff --binary HEAD | sha256sum | cut -d' ' -f1)
component_root=${MCP_LAB_COMPONENTS_ROOT:-"$root"}
bd=$(mcp-lab --root "$component_root" components list | python3 -c '
import json, sys
for component in json.load(sys.stdin):
    if component["id"] == "beads" and component["integrity_verified"]:
        print(component["binary"])
        break
else:
    raise SystemExit("Install the pinned Beads component with mcp-lab components install beads.")
')
BD_DISABLE_METRICS=1 "$bd" init --sandbox --skip-agents --skip-hooks --non-interactive \
    --setup-exclude --init-if-missing --from-jsonl --prefix mcplab
test "$(git rev-parse HEAD)" = "$head"
tracked_after=$(git diff --binary HEAD | sha256sum | cut -d' ' -f1)
if test "$tracked_after" != "$tracked_before"; then
    echo "Beads setup changed tracked repository files; inspect the checkout." >&2
    exit 1
fi
if test -n "$(git status --porcelain --untracked-files=all -- .beads)"; then
    echo "Beads setup left unexpected tracked or untracked files in .beads." >&2
    exit 1
fi
