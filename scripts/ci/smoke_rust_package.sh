#!/bin/sh
# Exercise the checkout launcher and offline packager with a dependency-free crate.
# Isolate both Cargo's target tree and the deliberate input change below.
set -eu
umask 077
export LC_ALL=C
unset CDPATH MCP_LAB_TEST_CHANGE_FIXTURE
here=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
script=scripts/package-rust-core.sh
fixture=$(mktemp -d -- '/tmp/mcp-package fixture.XXXXXX')
trap 'rm -rf -- "$fixture"' EXIT
trap 'exit 1' HUP INT TERM
CDPATH= cd -- "$fixture"
core=experiments/core-rs
mkdir -p scripts "$core/src/sample" versions
cp "$here/$script" "$here/scripts/mcp-lab-experimental" scripts/
cp "$here/LICENSE" .
printf '{}\n' > versions/components.lock.json
printf '{}\n' > "$core/example.json"
printf 'sample\n' > "$core/project_unicode15.txt"
printf 'SELECT 1;\n' > "$core/src/registry.sql"
printf '[package]\nname="mcp-lab-core-spike"\nversion="0.0.0"\nedition="2024"\n' > "$core/Cargo.toml"
printf 'pub const FLAG: &str = "--version";\n' > "$core/src/sample/mod.rs"
cat > "$core/src/main.rs" <<'RS'
mod sample;
fn main() {
    let arg = std::env::args().nth(1);
    if arg.as_deref() == Some("--schema") {
        print!("{}", include_str!("registry.sql"));
        return;
    }
    assert_eq!(arg.as_deref(), Some(sample::FLAG));
    assert_eq!(option_env!("MCP_LAB_GIT_SHA"), Some("unknown"));
    assert_eq!(include_str!("../example.json").trim(), "{}");
    assert_eq!(include_str!("../project_unicode15.txt").trim(), "sample");
    assert_eq!(include_str!("../../../versions/components.lock.json").trim(), "{}");
    match std::env::var("MCP_LAB_TEST_CHANGE_FIXTURE").as_deref() {
        Ok("json") => std::fs::write("experiments/core-rs/example.json", "{}\n\n").unwrap(),
        Ok("sql") => std::fs::write("experiments/core-rs/src/registry.sql", "SELECT 22;\n").unwrap(),
        _ => {}
    }
    println!("mcp-lab-core-spike {}", env!("CARGO_PKG_VERSION"));
}
RS

export RUSTUP_AUTO_INSTALL=0 CARGO_TARGET_DIR="$fixture/target" MCP_LAB_GIT_SHA=ignored
cargo generate-lockfile --offline --manifest-path "$core/Cargo.toml"
"$script" "$fixture/first"
test "$(first/mcp-lab-experimental --version)" = "mcp-lab-core-spike 0.0.0"
(cd first && sha256sum --check --strict SHA256SUMS)

# Check the complete record against an independently enumerated input list.
sha256sum -- "$core"/Cargo.toml "$core"/Cargo.lock "$core"/project_unicode15.txt \
    "$core"/example.json "$core"/src/main.rs "$core"/src/sample/mod.rs "$core"/src/registry.sql \
    versions/components.lock.json scripts/package-rust-core.sh scripts/mcp-lab-experimental LICENSE > inventory
sort inventory > sorted
hash() { sha256sum < "$1" | cut -d' ' -f1; }
cat > expected <<EOF
format=mcp-lab-experimental-v1
rustc=1.99.1
cargo=1.99.1
cargo_toml_sha256=$(hash "$core/Cargo.toml")
cargo_lock_sha256=$(hash "$core/Cargo.lock")
components_lock_sha256=$(hash versions/components.lock.json)
inputs_sha256=$(hash sorted)
EOF
cmp expected first/BUILDINFO

# Only the embedded SQL changes. Reject drift during packaging; a clean rebuild
# must fingerprint the new SQL and install a binary that contains it.
test "$(first/libexec/mcp-lab-core-spike --schema)" = 'SELECT 1;'
if MCP_LAB_TEST_CHANGE_FIXTURE=sql "$script" "$fixture/sql-drift" > log 2>&1; then exit 1; fi
grep -qF 'package inputs changed' log
test ! -e sql-drift
"$script" "$fixture/second"
test "$(second/libexec/mcp-lab-core-spike --schema)" = 'SELECT 22;'
first_inputs=$(sed -n 's/^inputs_sha256=//p' first/BUILDINFO)
second_inputs=$(sed -n 's/^inputs_sha256=//p' second/BUILDINFO)
test -n "$second_inputs"
test "$first_inputs" != "$second_inputs"

if MCP_LAB_TEST_CHANGE_FIXTURE=json "$script" "$fixture/drift" > log 2>&1; then exit 1; fi
grep -qF 'package inputs changed' log
test ! -e drift

# All regular source assets are hashed; symlinks and special files still fail.
for kind in link fifo; do
    case "$kind" in
        link) ln -s registry.sql "$core/src/extra" ;;
        fifo) mkfifo "$core/src/extra" ;;
    esac
    if "$script" "$fixture/nonregular" > log 2>&1; then exit 1; fi
    grep -qF 'expected regular Rust source files' log
    test ! -e nonregular
    rm -- "$core/src/extra"
done

for member in BUILDINFO libexec/mcp-lab-core-spike; do
    cp "first/$member" saved
    printf x >> "first/$member"
    if (cd first && sha256sum --check --strict SHA256SUMS) > log 2>&1; then
        echo "Checksum accepted a modified $member" >&2
        exit 1
    fi
    grep -qF "$member: FAILED" log
    mv saved "first/$member"
done
(cd first && sha256sum --check --strict SHA256SUMS)
echo 'Rust bundle receipt, source drift and corruption checks passed'

# The checkout launcher must cache Cargo's chosen artifact, not an old binary
# in the default target tree. The fixture's external CARGO_TARGET_DIR has spaces.
cp -- "$here/mcp-lab" .
name=mcp-lab-core-spike
mkdir -p "$core/target/release" "$fixture/cargo-fails"
printf '#!/bin/sh\necho stale-default\n' > "$core/target/release/$name"
chmod +x "$core/target/release/$name"
export MCP_LAB_BIN="$fixture/launcher bin" MCP_LAB_GIT_SHA=unknown
test "$(./mcp-lab --version)" = "$name 0.0.0"
test "$(ls -A -- "$MCP_LAB_BIN")" = "$name"

# A warm cache and an unusable existing entry must not even invoke Cargo.
export MCP_LAB_TEST_CARGO_TRACE="$fixture/cargo-called"
printf '#!/bin/sh\n: > "$MCP_LAB_TEST_CARGO_TRACE"\nexit 91\n' > "$fixture/cargo-fails/cargo"
chmod +x "$fixture/cargo-fails/cargo"
export PATH="$fixture/cargo-fails:$PATH"
test "$(./mcp-lab --version)" = "$name 0.0.0"
export MCP_LAB_BIN="$fixture/occupied"
mkdir -- "$MCP_LAB_BIN"
printf 'keep me\n' > "$MCP_LAB_BIN/$name"
if ./mcp-lab --version > log 2>&1; then exit 1; fi
grep -qF 'leaving it untouched' log
test "$(cat "$MCP_LAB_BIN/$name")" = 'keep me'
test ! -e "$MCP_LAB_TEST_CARGO_TRACE"

# A failed cold build leaves neither a cached executable nor a partial stage.
export MCP_LAB_BIN="$fixture/failed build"
if ./mcp-lab --version > log 2>&1; then exit 1; fi
test -f "$MCP_LAB_TEST_CARGO_TRACE"
test -z "$(ls -A -- "$MCP_LAB_BIN")"
echo 'Checkout launcher selected the configured artifact and preserved its cache'
