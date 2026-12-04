ARG PYTHON_BASE_IMAGE=python:3.12.16-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

FROM ${PYTHON_BASE_IMAGE} AS downloads
ARG TARGETARCH
ARG TUNNEL_CLIENT_VERSION=0.0.20
ARG GITLEAKS_VERSION=8.30.1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl unzip tar \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /out /tmp/tunnel /tmp/gitleaks

RUN set -eux; \
    case "$TARGETARCH" in \
      amd64) tc_arch=amd64; tc_sha=2f06ce5a17425c74a827e7038692936e973ae388e7eec728c40efee1fb5f139d; gl_arch=x64; gl_sha=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb ;; \
      arm64) tc_arch=arm64; tc_sha=2d89946c23111eb910f1bd4e7c5c4bfedfd73ac0dc9828aefc36294cfeae491f; gl_arch=arm64; gl_sha=e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080 ;; \
      *) echo "unsupported TARGETARCH: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    curl -fsSL --retry 3 "https://github.com/openai/tunnel-client/releases/download/v${TUNNEL_CLIENT_VERSION}/tunnel-client-v${TUNNEL_CLIENT_VERSION}-linux-${tc_arch}.zip" -o /tmp/tunnel-client.zip; \
    echo "$tc_sha  /tmp/tunnel-client.zip" | sha256sum -c -; \
    unzip -q /tmp/tunnel-client.zip -d /tmp/tunnel; \
    tc_bin="$(find /tmp/tunnel -type f -name tunnel-client -print -quit)"; \
    test -n "$tc_bin"; install -m 0755 "$tc_bin" /out/tunnel-client; \
    curl -fsSL --retry 3 "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_linux_${gl_arch}.tar.gz" -o /tmp/gitleaks.tar.gz; \
    echo "$gl_sha  /tmp/gitleaks.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/gitleaks.tar.gz -C /tmp/gitleaks; \
    gl_bin="$(find /tmp/gitleaks -type f -name gitleaks -print -quit)"; \
    test -n "$gl_bin"; install -m 0755 "$gl_bin" /out/gitleaks; \
    /out/tunnel-client --version; /out/gitleaks version

FROM ${PYTHON_BASE_IMAGE} AS common
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/workspace/apps/control-plane/src \
    MCP_LAB_IN_CONTAINER=1 \
    MCP_LAB_ROOT=/workspace \
    MCP_LAB_CONFIG_PATH=/workspace/.state/config.json \
    HOME=/workspace/.state/home \
    XDG_CONFIG_HOME=/workspace/.state/config \
    XDG_DATA_HOME=/workspace/.state/data \
    XDG_STATE_HOME=/workspace/.state/state

RUN apt-get update \
    && apt-get install -y --no-install-recommends bash ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY --from=downloads /out/tunnel-client /usr/local/bin/tunnel-client
COPY --from=downloads /out/gitleaks /usr/local/bin/gitleaks
WORKDIR /workspace
COPY apps/control-plane/src /workspace/apps/control-plane/src
COPY scripts /workspace/scripts
COPY pyproject.toml /workspace/pyproject.toml

RUN mkdir -p /workspace/.state/home /workspace/.state/config /workspace/.state/data /workspace/.state/state /workspace/.state/logs /run/secrets \
    && chown -R 65532:65532 /workspace/.state /run/secrets

ENTRYPOINT ["python","-m","mcp_lab_control.cli"]

FROM common AS candidate
ARG SOURCE_MANIFEST_SHA256
COPY --from=admitted_runtime . /workspace/runtime
RUN python /workspace/scripts/qualify_candidate.py check /workspace/runtime "$SOURCE_MANIFEST_SHA256" \
    && gitleaks dir --redact --no-banner /workspace/runtime \
    && python -m pip install --no-cache-dir --require-hashes -r /workspace/runtime/requirements.lock \
    && python -m pip check
LABEL com.mcp-lab.source-manifest-sha256=$SOURCE_MANIFEST_SHA256
USER 65532:65532

FROM common AS runtime
COPY runtime /workspace/runtime
RUN if [ -f /workspace/runtime/requirements.lock ]; then \
      python -m pip install --no-cache-dir --require-hashes -r /workspace/runtime/requirements.lock; \
    fi
USER 65532:65532
