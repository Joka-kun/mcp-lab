ARG PYTHON_BASE_IMAGE=python:3.12.16-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

FROM ${PYTHON_BASE_IMAGE} AS build
ENV UV_PROJECT_ENVIRONMENT=/opt/mcp-lab/.venv \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /build
COPY pyproject.toml uv.lock ./
RUN python -m pip install --no-cache-dir uv==0.10.0 \
    && uv sync --locked --no-dev --no-install-project
COPY src ./src
COPY versions ./versions
RUN uv sync --locked --no-dev --no-editable

# Native components use a separate cache layer so unrelated Python changes do
# not repeat release downloads. Only binaries and receipts reach the final image.
FROM ${PYTHON_BASE_IMAGE} AS native-components
ENV PYTHONDONTWRITEBYTECODE=1
WORKDIR /bundle
COPY src/mcp_lab/__init__.py src/mcp_lab/artifacts.py src/mcp_lab/components.py ./mcp_lab/
COPY versions/components.lock.json ./versions/components.lock.json
RUN python -c 'from pathlib import Path; from mcp_lab.artifacts import install_component; root = Path.cwd(); [install_component(root, name, manifest_path=root / "versions/components.lock.json") for name in ("beads", "openspec", "codebase-memory")]' \
    && find .state/components -type f -name '*.install.lock' -delete \
    && chmod -R a+rX,a-w .state/components

FROM ${PYTHON_BASE_IMAGE} AS runtime
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && install -d -m 0700 -o 65532 -g 65532 /var/lib/mcp-lab/.state \
    && install -m 0600 -o 65532 -g 65532 /dev/null /var/lib/mcp-lab/.state/.keep
COPY --from=build /opt/mcp-lab/.venv /opt/mcp-lab/.venv
COPY --from=native-components /bundle/.state/components /opt/mcp-lab/components
ENV PATH="/opt/mcp-lab/.venv/bin:${PATH}" \
    HOME=/tmp \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MCP_LAB_BUNDLED_COMPONENTS_DIR=/opt/mcp-lab/components \
    MCP_LAB_ROOT=/var/lib/mcp-lab \
    MCP_LAB_STATE_DIR=/var/lib/mcp-lab/.state/registry
WORKDIR /var/lib/mcp-lab
USER 65532:65532
ENTRYPOINT ["mcp-lab"]
CMD ["server", "run"]
