ARG RUST_BASE_IMAGE=rust:1.99.1-slim-bookworm
ARG RUNTIME_BASE_IMAGE=debian:bookworm-slim

ARG MCP_LAB_COMPONENTS_IMAGE=scratch

# Pinned Docker CLI client bundled into the primary image (client binary only;
# the raw Docker socket is never mounted). Digests are per architecture.
ARG DOCKER_CLI_VERSION=28.5.2
ARG DOCKER_CLI_AMD64_SHA256=ea90cfd12e1eeb12aa1c971741adb8bd4ed88e2a574eaac13f5029a1dbc6300d
ARG DOCKER_CLI_ARM64_SHA256=9e4f82996ab790724094475ebed33a736434bfe5d45231b676fef22ffb80044d

FROM ${MCP_LAB_COMPONENTS_IMAGE} AS component-seed

# Build the Rust Core binary once; every later stage reuses it.
FROM ${RUST_BASE_IMAGE} AS build
WORKDIR /build
COPY experiments/core-rs ./experiments/core-rs
COPY versions ./versions
RUN cargo build --release --locked --manifest-path experiments/core-rs/Cargo.toml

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
    ./mcp-lab components install "$component"
done
# Copy each installed component (binary + receipt) into the bundle, preserving
# the <component>/<version>/<arch>/{bin,install.json} layout the Core expects.
find "$MCP_LAB_STATE_DIR/.state/components" -mindepth 3 -maxdepth 3 -type d | while read -r arch_dir; do
    rel=${arch_dir#"$MCP_LAB_STATE_DIR/.state/components/"}
    mkdir -p "/bundle/components/$rel/bin"
    cp "$arch_dir"/bin/* "/bundle/components/$rel/bin/"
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
    && apt-get install -y --no-install-recommends git openssh-client \
    && rm -rf /var/lib/apt/lists/* \
    && printf 'mcp-lab:x:65532:65532:MCP Lab:/tmp:/bin/sh\n' >> /etc/passwd \
    && install -d -m 0700 -o 65532 -g 65532 /var/lib/mcp-lab/.state \
    && install -m 0600 -o 65532 -g 65532 /dev/null /var/lib/mcp-lab/.state/.keep
COPY --from=build /build/experiments/core-rs/target/release/mcp-lab-core-spike /usr/local/bin/mcp-lab
COPY --from=native-components /bundle/components /opt/mcp-lab/components
COPY --from=docker-cli /usr/bin/docker /usr/bin/docker
# Immutable build identity: the Git SHA build argument is stamped into the
# distribution; the Core reports it without a Git subprocess.
ARG MCP_LAB_GIT_SHA=unknown
RUN printf '{"git_sha": "%s"}\n' "${MCP_LAB_GIT_SHA}" > /opt/mcp-lab/build.json
# Independent reviewer for the developer workflow: dev_review launches it in
# the isolated review checkout; it re-runs the unit suite and emits the verdict.
COPY --chmod=0755 scripts/review/mcp-lab-review /opt/mcp-lab-review/review
ENV PATH="/usr/local/bin:${PATH}" \
    HOME=/tmp \
    MCP_LAB_BUNDLED_COMPONENTS_DIR=/opt/mcp-lab/components \
    MCP_LAB_ROOT=/var/lib/mcp-lab \
    MCP_LAB_STATE_DIR=/var/lib/mcp-lab/.state/registry
WORKDIR /var/lib/mcp-lab
USER 65532:65532
ENTRYPOINT ["mcp-lab"]
CMD ["server", "run"]