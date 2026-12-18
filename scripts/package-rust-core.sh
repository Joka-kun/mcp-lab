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

record_digest() {
    digest=$(sha256sum < "$2")
    printf '%s=%s\n' "$1" "${digest%% *}"
}

# Describe the current crate layout, even in a source archive without .git.
# Keep variable filenames local. Do not copy paths, timestamps or a claimed
# revision from the build environment into the receipt.
build_info() {
    core=experiments/core-rs
    set -- "$core"/Cargo.toml "$core"/Cargo.lock "$core"/project_unicode15.txt \
        "$core"/*.json versions/components.lock.json scripts/package-rust-core.sh \
        scripts/mcp-lab-experimental LICENSE
    for input do
        if [ ! -f "$input" ] || [ -L "$input" ]; then
            echo 'mcp-lab: expected regular package inputs' >&2
            return 1
        fi
    done
    special=$(find "$core/src" ! -type d ! -type f -print -quit)
    if [ -n "$special" ]; then
        echo 'mcp-lab: expected regular Rust source files' >&2
        return 1
    fi
    # Separate steps: a failed read must not be masked by a successful sort.
    # include_str! and include_bytes! can compile files with any extension.
    find "$core/src" -type f -exec sha256sum -- {} + > "$stage/inputs"
    sha256sum -- "$@" >> "$stage/inputs"
    LC_ALL=C sort "$stage/inputs" > "$stage/sorted"
    printf 'format=mcp-lab-experimental-v1\nrustc=%s\ncargo=%s\n' "$required_rust" "$required_rust"
    record_digest cargo_toml_sha256 "$core/Cargo.toml"
    record_digest cargo_lock_sha256 "$core/Cargo.lock"
    record_digest components_lock_sha256 versions/components.lock.json
    record_digest inputs_sha256 "$stage/sorted"
}

build_info > "$stage/BUILDINFO"
install -m 700 -- scripts/mcp-lab-experimental "$stage/mcp-lab-experimental"
install -m 600 -- LICENSE "$stage/LICENSE"
export RUSTC="$rustc_path" RUSTC_WRAPPER= RUSTC_WORKSPACE_WRAPPER= CARGO_INCREMENTAL=0
export MCP_LAB_GIT_SHA=unknown
"$cargo_path" install --frozen --no-track --jobs 2 \
    --path experiments/core-rs --bin mcp-lab-core-spike --root "$stage"
"$stage/bin/mcp-lab-core-spike" --version

build_info > "$stage/after"
if ! cmp -s "$stage/BUILDINFO" "$stage/after"; then
    echo 'mcp-lab: package inputs changed during build; retry from a stable checkout' >&2
    exit 1
fi
(
    CDPATH= cd -- "$stage"
    mv -- bin libexec
    sha256sum -- mcp-lab-experimental libexec/mcp-lab-core-spike LICENSE BUILDINFO > SHA256SUMS
)
(
    CDPATH= cd -- "$parent"
    private_parent || exit 1
    # Stay anchored in the selected parent and refuse even a late collision.
    mkdir -m 700 -- "./$name"
    CDPATH= cd -- "./$name"
    mkdir -m 700 -- libexec
    install -m 700 -- "$stage/libexec/mcp-lab-core-spike" libexec/mcp-lab-core-spike
    install -m 700 -- "$stage/mcp-lab-experimental" mcp-lab-experimental
    install -m 600 -- "$stage/LICENSE" "$stage/BUILDINFO" "$stage/SHA256SUMS" .
    sha256sum --check --strict SHA256SUMS
)
printf 'Experimental local bundle: %s\n' "$destination"
