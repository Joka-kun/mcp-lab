#!/bin/sh
# Exercise the real offline packager with a dependency-free source archive.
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
printf '[package]\nname="mcp-lab-core-spike"\nversion="0.0.0"\nedition="2024"\n' > "$core/Cargo.toml"
printf 'pub const FLAG: &str = "--version";\n' > "$core/src/sample/mod.rs"
cat > "$core/src/main.rs" <<'RS'
mod sample;
fn main() {
    assert_eq!(std::env::args().nth(1).as_deref(), Some(sample::FLAG));
    assert_eq!(option_env!("MCP_LAB_GIT_SHA"), Some("unknown"));
    assert_eq!(include_str!("../example.json").trim(), "{}");
    assert_eq!(include_str!("../project_unicode15.txt").trim(), "sample");
    assert_eq!(include_str!("../../../versions/components.lock.json").trim(), "{}");
    if std::env::var_os("MCP_LAB_TEST_CHANGE_FIXTURE").is_some() {
        std::fs::write("experiments/core-rs/example.json", "{}\n\n").unwrap();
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
    "$core"/example.json "$core"/src/main.rs "$core"/src/sample/mod.rs \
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

if MCP_LAB_TEST_CHANGE_FIXTURE=1 "$script" "$fixture/drift" > log 2>&1; then exit 1; fi
grep -qF 'package inputs changed' log
test ! -e drift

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
