#!/bin/sh
# Stage a local experimental bundle; never install into PATH or a live state root.
set -eu
umask 077

if [ "$#" -ne 1 ]; then
    echo "Usage: $0 /absolute/path/to/new-bundle" >&2
    exit 2
fi
destination=$1
case "$destination" in
    */) echo 'mcp-lab: omit the trailing slash on the new bundle path' >&2; exit 2 ;;
    /*) ;;
    *) echo 'mcp-lab: use an absolute bundle path' >&2; exit 2 ;;
esac
parent=$(dirname -- "$destination")
name=$(basename -- "$destination")
if [ -e "$destination" ] || [ -L "$destination" ]; then
    echo 'mcp-lab: bundle path already exists; leaving it untouched' >&2
    exit 1
fi

private_parent() {
    [ "$(stat -c %u -- .)" = "$(id -u)" ] || return 1
    mode=$(stat -c %a -- .) || return 1
    [ "$((0$mode & 022))" -eq 0 ]
}
if ! (CDPATH= cd -- "$parent" && private_parent); then
    echo 'mcp-lab: bundle parent must exist, be owned by you and not be group/world writable' >&2
    exit 1
fi

CDPATH= cd -- "$(dirname -- "$0")/.."
required_rust=1.99.1
export RUSTUP_AUTO_INSTALL=0
rustc_path=$(command -v rustc || :)
cargo_path=$(command -v cargo || :)
if [ -z "$rustc_path" ] || [ -z "$cargo_path" ]; then
    echo "mcp-lab: provision rustc and cargo $required_rust and the locked Cargo cache" >&2
    exit 1
fi
case "$("$rustc_path" --version):$("$cargo_path" --version)" in
    "rustc $required_rust "*":cargo $required_rust "*) ;;
    *) echo "mcp-lab: requires rustc and cargo $required_rust on PATH" >&2; exit 1 ;;
esac

stage=$(mktemp -d -- /tmp/mcp-rust-core-package.XXXXXX)
trap 'rm -rf -- "$stage"' EXIT
trap 'exit 1' HUP INT TERM
export RUSTC="$rustc_path" RUSTC_WRAPPER= RUSTC_WORKSPACE_WRAPPER= CARGO_INCREMENTAL=0
"$cargo_path" install --frozen --no-track --jobs 2 \
    --path experiments/core-rs --bin mcp-lab-core-spike --root "$stage"
"$stage/bin/mcp-lab-core-spike" --version

source=$PWD
(
    CDPATH= cd -- "$parent"
    private_parent || exit 1
    # Stay anchored in the selected parent and refuse even a late collision.
    mkdir -m 700 -- "./$name"
    CDPATH= cd -- "./$name"
    mkdir -m 700 -- libexec
    install -m 700 -- "$stage/bin/mcp-lab-core-spike" libexec/mcp-lab-core-spike
    install -m 700 -- "$source/scripts/mcp-lab-experimental" mcp-lab-experimental
    install -m 600 -- "$source/LICENSE" LICENSE
    sha256sum -- mcp-lab-experimental libexec/mcp-lab-core-spike LICENSE > SHA256SUMS
    sha256sum --check SHA256SUMS
)
printf 'Experimental local bundle: %s\n' "$destination"
