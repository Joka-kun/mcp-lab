#!/usr/bin/env bash
# Verify the repository-managed Beads bootstrap is idempotent and preserves
# existing task state, tracked-file edits and local .beads policy edits.
#
# Requires BEADS_BIN (checksum-verified bd) and GITHUB_WORKSPACE (the checkout)
# in the environment; scripts/ci/run-checks.sh exports both.
set -euo pipefail

: "${BEADS_BIN:?BEADS_BIN must point to the checksum-verified bd executable}"
: "${GITHUB_WORKSPACE:?GITHUB_WORKSPACE must point to the checkout}"
: "${MCP_LAB_COMPONENTS_ROOT:?MCP_LAB_COMPONENTS_ROOT must point to the private component project}"

fixture=$(mktemp -d)
trap 'rm -rf -- "$fixture"' EXIT
git archive HEAD | tar -xf - -C "$fixture"
(
  cd "$fixture"
  export BD_DISABLE_METRICS=1
  git init -q
  git add .
  git -c user.name=Fixture -c user.email=fixture@example.invalid commit -qm base
  printf '\nlocal fixture edit\n' >> README.md
  tracked_before=$(git diff --binary HEAD | sha256sum | cut -d' ' -f1)
  bash scripts/init-beads.sh
  test "$(git diff --binary HEAD | sha256sum | cut -d' ' -f1)" = "$tracked_before"
  "$BEADS_BIN" show mcplab-accept --json > /dev/null
  "$BEADS_BIN" close mcplab-accept --reason "Verify bootstrap preserves existing task state"
  bash scripts/init-beads.sh
  "$BEADS_BIN" show mcplab-accept --json |
    jq -e 'if type == "array" and length > 0 then .[0] | type == "object" and .status == "closed" else false end' >/dev/null
  test "$(git diff --binary HEAD | sha256sum | cut -d' ' -f1)" = "$tracked_before"
  test -z "$(git status --porcelain --untracked-files=all -- .beads)"
  printf '\nlocal policy edit\n' >> .beads/config.yaml
  beads_before=$(git diff --binary HEAD -- .beads | sha256sum | cut -d' ' -f1)
  if bash scripts/init-beads.sh; then
    echo "Beads bootstrap must refuse pre-existing .beads edits" >&2
    exit 1
  fi
  test "$(git diff --binary HEAD -- .beads | sha256sum | cut -d' ' -f1)" = "$beads_before"
)