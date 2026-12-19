ARG RUST_BASE_IMAGE=rust:1.99.1-slim-bookworm
ARG RUNTIME_BASE_IMAGE=debian:trixie-slim

ARG MCP_LAB_COMPONENTS_IMAGE=scratch

# Pinned Docker CLI client bundled into the primary image (client binary only;
# the raw Docker socket is never mounted). Digests are per architecture.
ARG DOCKER_CLI_VERSION=29.10.2
ARG DOCKER_CLI_AMD64_SHA256=6813af07af22b513006ef8c5a06ce9de8e19342274fdd300999ebd11ef5501d9
ARG DOCKER_CLI_ARM64_SHA256=99b00c61e432feedd1c723fb95c9d8b639e7d46948d527346764f467611d205f

FROM ${MCP_LAB_COMPONENTS_IMAGE} AS component-seed

# Build the Rust Core binary once; every later stage reuses it.
FROM ${RUST_BASE_IMAGE} AS build
WORKDIR /build
COPY experiments/core-rs ./experiments/core-rs
COPY versions ./versions
ARG MCP_LAB_GIT_SHA=unknown
RUN cargo build --release --locked --manifest-path experiments/core-rs/Cargo.toml --bin mcp-lab-core-spike

# CI-only client, excluded from the runtime image.
FROM build AS broker-probe
COPY experiments/core-rs/examples/broker_probe.rs ./experiments/core-rs/examples/
RUN cargo build --release --locked --manifest-path experiments/core-rs/Cargo.toml --example broker_probe
ENTRYPOINT ["/build/experiments/core-rs/target/release/examples/broker_probe"]

# Native components use a separate cache layer so unrelated source changes do
# not repeat release downloads. The Rust binary installs and receipts each
# component; only binaries and receipts reach the final image.
FROM ${RUST_BASE_IMAGE} AS native-components
ENV MCP_LAB_STATE_DIR=/tmp/mcp-lab-bundle/.state
WORKDIR /bundle
COPY --from=build /build/experiments/core-rs/target/release/mcp-lab-core-spike ./mcp-lab
COPY versions/components.lock.json ./versions/components.lock.json
RUN --mount=type=bind,from=component-seed,target=/seed <<'SH'
set -eu
mkdir -p /tmp/mcp-lab-bundle && chmod 700 /tmp/mcp-lab-bundle
mkdir -m 700 -p "$MCP_LAB_STATE_DIR"
mkdir -p "$MCP_LAB_STATE_DIR/versions" && cp versions/components.lock.json "$MCP_LAB_STATE_DIR/versions/components.lock.json"
if [ -d /seed/opt/mcp-lab/components ]; then
    export MCP_LAB_BUNDLED_COMPONENTS_DIR=/seed/opt/mcp-lab/components
fi
for component in beads openspec codebase-memory; do
    echo "Preparing $component"
    # The installer verifies the pin and may select an existing seed in place.
    # Package only its selected executable and receipt, including mixed caches.
    output=$(./mcp-lab components install "$component") || { echo "$output" >&2; exit 1; }
    printf '%s\n' "$output"
    binary=$(printf '%s\n' "$output" | sed -n "1s/^Installed candidate: $component -> //p")
    case "$binary" in
        /seed/opt/mcp-lab/components/"$component"/*/*/bin/*) base=/seed/opt/mcp-lab/components ;;
        "$MCP_LAB_STATE_DIR/.state/components/$component/"*/*/bin/*) base="$MCP_LAB_STATE_DIR/.state/components" ;;
        *) echo "Unexpected binary location for $component" >&2; exit 1 ;;
    esac
    arch_dir=${binary%/bin/*}
    rel=${arch_dir#"$base/"}
    mkdir -p "/bundle/components/$rel/bin"
    cp "$binary" "/bundle/components/$rel/bin/"
    cp "$arch_dir/install.json" "/bundle/components/$rel/install.json"
    echo "Bundled $rel"
done
chmod -R a+rX,a-w /bundle/components
SH

# Pinned Docker CLI client: download, verify the per-architecture digest and
# extract only the docker client binary. The Docker daemon socket is never
# mounted into this image.
FROM ${RUNTIME_BASE_IMAGE} AS docker-cli
ARG TARGETARCH
ARG DOCKER_CLI_VERSION
ARG DOCKER_CLI_AMD64_SHA256
ARG DOCKER_CLI_ARM64_SHA256
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && case "$TARGETARCH" in \
         amd64) sub=x86_64; expected="$DOCKER_CLI_AMD64_SHA256" ;; \
         arm64) sub=aarch64; expected="$DOCKER_CLI_ARM64_SHA256" ;; \
         *) echo "unsupported TARGETARCH: $TARGETARCH" >&2; exit 1 ;; \
       esac \
    && url="https://download.docker.com/linux/static/stable/${sub}/docker-${DOCKER_CLI_VERSION}.tgz" \
    && curl -fsSL "$url" -o /tmp/docker.tgz \
    && actual=$(sha256sum /tmp/docker.tgz | cut -d' ' -f1) \
    && [ "$actual" = "$expected" ] || { echo "docker cli checksum mismatch: $actual != $expected" >&2; exit 1; } \
    && tar -xzf /tmp/docker.tgz -C /tmp docker/docker \
    && install -m 0755 /tmp/docker/docker /usr/bin/docker \
    && rm -f /tmp/docker.tgz /tmp/docker/docker

FROM ${RUNTIME_BASE_IMAGE} AS runtime
RUN apt-get update \
    && apt-get install -y --no-install-recommends git openssh-client bubblewrap util-linux sqlite3 \
    && git --no-lazy-fetch --version \
    && bwrap --help | grep -q -- --tmp-overlay \
    && test -x /usr/bin/unshare \
    && rm -rf /var/lib/apt/lists/* \
    && printf 'mcp-lab:x:65532:65532:MCP Lab:/tmp:/bin/sh\n' >> /etc/passwd \
    && install -d -m 0700 -o 65532 -g 65532 /var/lib/mcp-lab/.state /var/lib/mcp-integrations \
    && install -m 0600 -o 65532 -g 65532 /dev/null /var/lib/mcp-lab/.state/.keep
COPY --from=build /build/experiments/core-rs/target/release/mcp-lab-core-spike /usr/local/bin/mcp-lab
COPY versions/components.lock.json /opt/mcp-lab/versions/components.lock.json
# Git checkout permissions may be restricted by the builder umask.
RUN chmod 0644 /opt/mcp-lab/versions/components.lock.json
COPY --from=native-components /bundle/components /opt/mcp-lab/components
COPY _vendor/superpowers /opt/mcp-lab/_vendor/superpowers
RUN chmod -R a+rX,a-w /opt/mcp-lab/_vendor/superpowers
COPY --from=docker-cli /usr/bin/docker /usr/bin/docker
# Immutable build identity: the Git SHA build argument is stamped into the
# distribution; the Core reports it without a Git subprocess.
ARG MCP_LAB_GIT_SHA=unknown
RUN printf '{"git_sha": "%s"}\n' "${MCP_LAB_GIT_SHA}" > /opt/mcp-lab/build.json
ENV PATH="/usr/local/bin:${PATH}" \
    HOME=/tmp \
    MCP_LAB_SKILLS_ROOT=/opt/mcp-lab \
    MCP_LAB_COMPONENTS_MANIFEST=/opt/mcp-lab/versions/components.lock.json \
    MCP_LAB_BUNDLED_COMPONENTS_DIR=/opt/mcp-lab/components \
    MCP_LAB_ROOT=/var/lib/mcp-lab \
    MCP_LAB_STATE_DIR=/var/lib/mcp-lab/.state/registry
WORKDIR /var/lib/mcp-lab
USER 65532:65532
ENTRYPOINT ["mcp-lab"]
CMD ["server", "run"]