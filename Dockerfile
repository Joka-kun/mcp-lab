ARG PYTHON_BASE_IMAGE=python:3.12.16-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

FROM ${PYTHON_BASE_IMAGE} AS base
# The pinned official Python slim image already includes ca-certificates.

FROM base AS downloads
ARG TARGETARCH
ARG TUNNEL_CLIENT_VERSION=0.0.20
COPY scripts/fetch_pinned_artifact.py /usr/local/bin/fetch-pinned-artifact
RUN set -eux; \
    mkdir -p /out; \
    case "$TARGETARCH" in \
      amd64) tc_arch=amd64; tc_sha=2f06ce5a17425c74a827e7038692936e973ae388e7eec728c40efee1fb5f139d ;; \
      arm64) tc_arch=arm64; tc_sha=2d89946c23111eb910f1bd4e7c5c4bfedfd73ac0dc9828aefc36294cfeae491f ;; \
      *) echo "unsupported TARGETARCH: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    python /usr/local/bin/fetch-pinned-artifact \
      --url "https://github.com/openai/tunnel-client/releases/download/v$TUNNEL_CLIENT_VERSION/tunnel-client-v$TUNNEL_CLIENT_VERSION-linux-$tc_arch.zip" \
      --sha256 "$tc_sha" --archive-format zip --member tunnel-client --output /out/tunnel-client; \
    /out/tunnel-client --version

FROM base AS common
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

WORKDIR /workspace

ENTRYPOINT ["python","-m","mcp_lab_control.cli"]

FROM common AS runtime
COPY runtime /workspace/runtime
RUN if [ -f /workspace/runtime/server.py ] && [ -f /workspace/runtime/requirements.lock ]; then \
      python -m pip install --disable-pip-version-check --no-cache-dir --require-hashes --only-binary=:all: -r /workspace/runtime/requirements.lock; \
    fi \
    && python -m pip check \
    && python -m pip uninstall --yes pip \
    && rm -f /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.12 \
    && rm -rf /usr/local/lib/python3.12/ensurepip \
    && python -c 'import importlib.util; from pathlib import Path; assert importlib.util.find_spec("pip") is None; assert importlib.util.find_spec("ensurepip") is None; assert not any((Path("/usr/local/bin") / name).exists() for name in ("pip","pip3","pip3.12"))'
COPY --from=downloads /out/tunnel-client /usr/local/bin/tunnel-client
COPY apps/control-plane/src /workspace/apps/control-plane/src
COPY scripts/verify_runtime.py /workspace/scripts/verify_runtime.py
USER 65532:65532
