#!/bin/sh
# Fresh, local installation only. Never reuse an operator's deployment.
set -eu
umask 077
cd "$(dirname "$0")/.."
if [ "$#" -ne 0 ] || [ -e .env ] || [ -L .env ]; then
    echo "Expected a fresh checkout without .env and no installation arguments." >&2
    exit 2
fi
endpoint=${DOCKER_HOST:-$(docker context inspect --format '{{.Endpoints.docker.Host}}')}
[ "$endpoint" = unix:///var/run/docker.sock ] && [ -S /var/run/docker.sock ] || {
    echo 'Fresh installation requires a local Docker Engine on /var/run/docker.sock.' >&2
    exit 1
}
docker compose version >/dev/null
base=${XDG_STATE_HOME:-"$HOME/.local/state"}/mcp-lab
case "$base" in /*) ;; *) exit 2 ;; esac
case "$base" in *[!a-zA-Z0-9_./-]*|"$PWD"|"$PWD"/*) echo 'Choose an external, simple absolute XDG_STATE_HOME.' >&2; exit 2 ;; esac
mkdir -p "$base"
base=$(cd "$base" && pwd -P)
case "$base/" in "$PWD/"*) exit 2 ;; esac
state=$(mktemp -d "$base/standalone-XXXXXXXX")
project=$(basename "$state" | tr '[:upper:]' '[:lower:]')
sha=$(git rev-parse --verify HEAD)
image=mcp-lab:$project
echo "Preparing $project in $state"
docker build --build-arg "MCP_LAB_GIT_SHA=$sha" -t "$image" .
docker run --rm --pull=never --network none --read-only --user 0:0 \
    --cap-drop ALL --cap-add CHOWN --security-opt no-new-privileges \
    --mount "type=bind,src=$state,dst=/state" --entrypoint chown "$image" 65532:65532 /state
docker run --rm --pull=never --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges --mount "type=bind,src=$state,dst=/state" \
    --entrypoint mkdir "$image" -m 700 /state/run /state/broker /state/projects
# Noclobber protects a competing installer. Compose reads these settings on later calls.
set -C
printf '%s\n' "COMPOSE_PROJECT_NAME=$project" "MCP_LAB_IMAGE=$image" \
    "MCP_LAB_STATE_ROOT=$state" "MCP_LAB_GIT_SHA=$sha" \
    "MCP_LAB_DOCKER_GID=$(stat -c %g /var/run/docker.sock)" > .env
compose() {
    env -i HOME="$HOME" PATH="$PATH" docker --host unix:///var/run/docker.sock compose -f compose.yaml "$@"
}
compose up --no-build --wait --wait-timeout 90
compose exec -T mcp mcp-lab --version
compose ps
