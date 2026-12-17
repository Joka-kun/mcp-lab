#!/usr/bin/env bash
# Reject tags that disagree with Cargo or have no unique, nonempty release notes.
set -euo pipefail
cd "$(dirname "$0")/.."
tag=${1:?expected vMAJOR.MINOR.PATCH}
version=$(cargo metadata --locked --no-deps --format-version 1 \
    --manifest-path experiments/core-rs/Cargo.toml | jq -er '.packages[] | select(.name=="mcp-lab-core-spike").version')
if [[ ! $tag =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ || $tag != "v$version" ]]; then
    echo "Expected release tag v$version" >&2
    exit 1
fi
awk -v heading="[$version]" '
    /^## \[/ {
        active = ($2 == heading)
        if (active) { matches++; print }
        next
    }
    active { print; if (NF) content=1 }
    END { if (matches != 1 || !content) {
        print "Expected one nonempty changelog entry for " heading > "/dev/stderr"
        exit 1
    }}
' CHANGELOG.md
