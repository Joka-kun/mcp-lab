#!/usr/bin/env bash
# Explicitly loads a temporary host AppArmor policy. Use only on a test host.
set -euo pipefail
if [[ ${1:-} != --confirm-host-profile || $# != 2 ]]; then
  echo "Usage: $0 --confirm-host-profile IMAGE" >&2
  exit 2
fi
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
profile="$root/deploy/security/native-v1.apparmor"
profiles=/sys/kernel/security/apparmor/profiles
sudo -n test -r "$profiles"
if sudo -n grep -q '^mcp-lab-native-v1 ' "$profiles"; then
  echo "Profile already loaded; refusing to replace host policy" >&2
  exit 1
fi
sudo -n apparmor_parser -a "$profile"
tmp=$(mktemp -d)
cleanup() {
  rm -rf -- "$tmp"
  sudo -n apparmor_parser -R "$profile" || { echo "Failed to unload temporary profile" >&2; return 1; }
}
trap cleanup EXIT
export MCP_LAB_QUALIFY_IMAGE="$2"
cat > "$tmp/compose.yaml" <<'COMPOSE'
services:
  mcp: &native_probe
    image: ${MCP_LAB_QUALIFY_IMAGE}
    pull_policy: never
    network_mode: none
    read_only: true
    cap_drop: [ALL]
    tmpfs:
      - /tmp:rw,nosuid,nodev,size=128m
    entrypoint: /bin/sh
  workflow-worker: *native_probe
COMPOSE
for service in mcp workflow-worker; do
  docker compose --project-directory "$root" -p "mcp-native-qual-$$" \
    -f "$tmp/compose.yaml" -f "$root/deploy/compose.native-isolation.yaml" \
    run --rm -T --no-deps "$service" -s < "$root/scripts/ci/native-container-probe.sh"
done
