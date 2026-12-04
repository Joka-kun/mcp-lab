#!/bin/sh
set -eu
umask 022

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
INPUT="$ROOT/lock-input/requirements.in"
OUTPUT=${1:-"$ROOT/runtime/requirements.lock"}

case "$OUTPUT" in
  /*) ;;
  *) OUTPUT="$PWD/$OUTPUT" ;;
esac

[ -f "$INPUT" ] || { echo "missing runtime dependency input: $INPUT" >&2; exit 2; }
[ "$(uname -s)" = "Linux" ] || { echo "lock generation requires Linux" >&2; exit 2; }

case "$(uname -m)" in
  x86_64|amd64)
    UV_ARCH="x86_64"
    UV_SHA256="f5721ccf97321af0b405ca7d615a830a332848e3dfb293bcd93e95c829ab37a9"
    ;;
  aarch64|arm64)
    UV_ARCH="aarch64"
    UV_SHA256="0fde2c32458c8679c6abfd391a99a3c313527d777859ac2331aa9882bff0aa9e"
    ;;
  *)
    echo "unsupported Linux architecture: $(uname -m)" >&2
    exit 2
    ;;
esac

TMP_DIR=$(mktemp -d)
OUTPUT_DIR=$(dirname -- "$OUTPUT")
TMP_OUTPUT="$OUTPUT.tmp.$$"
cleanup() {
  rm -rf -- "$TMP_DIR"
  rm -f -- "$TMP_OUTPUT"
}
trap cleanup EXIT HUP INT TERM
mkdir -p -- "$OUTPUT_DIR" "$TMP_DIR/home"

ARCHIVE="$TMP_DIR/uv.tar.gz"
URL="https://github.com/astral-sh/uv/releases/download/0.13.13/uv-$UV_ARCH-unknown-linux-gnu.tar.gz"
curl --proto '=https' --tlsv1.2 --fail --location --silent --show-error --retry 3 "$URL" -o "$ARCHIVE"
printf '%s  %s\n' "$UV_SHA256" "$ARCHIVE" | sha256sum --check --status || {
  echo "uv release archive SHA-256 mismatch" >&2
  exit 1
}
tar -xzf "$ARCHIVE" -C "$TMP_DIR"
UV_BIN="$TMP_DIR/uv-$UV_ARCH-unknown-linux-gnu/uv"
[ -x "$UV_BIN" ] || { echo "uv binary missing from verified archive" >&2; exit 1; }
UV_VERSION=$("$UV_BIN" --version)
case "$UV_VERSION" in
  "uv 0.13.13"*) ;;
  *) echo "unexpected uv version: $UV_VERSION" >&2; exit 1 ;;
esac

cd "$ROOT"
env -i PATH="$PATH" HOME="$TMP_DIR/home" TMPDIR="$TMP_DIR" UV_NO_CONFIG=1 UV_NO_PROGRESS=1 \
  "$UV_BIN" --no-config pip compile lock-input/requirements.in \
    --universal \
    --generate-hashes \
    --no-build \
    --python-version 3.12.16 \
    --no-header \
    --no-annotate \
    --default-index https://pypi.org/simple \
    --index-strategy first-index \
    --output-file "$TMP_OUTPUT"

chmod 0644 "$TMP_OUTPUT"
mv -f -- "$TMP_OUTPUT" "$OUTPUT"
printf 'Generated %s with uv 0.13.13 (%s host binary), universal Python 3.12.16 lock.\n' "$OUTPUT" "$UV_ARCH"
