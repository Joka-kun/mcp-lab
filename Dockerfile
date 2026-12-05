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

FROM ${PYTHON_BASE_IMAGE} AS runtime
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && install -d -m 0700 -o 65532 -g 65532 /var/lib/mcp-lab/.state \
    && install -m 0600 -o 65532 -g 65532 /dev/null /var/lib/mcp-lab/.state/.keep
COPY --from=build /opt/mcp-lab/.venv /opt/mcp-lab/.venv
ENV PATH="/opt/mcp-lab/.venv/bin:${PATH}" \
    HOME=/tmp \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MCP_LAB_ROOT=/var/lib/mcp-lab \
    MCP_LAB_STATE_DIR=/var/lib/mcp-lab/.state/registry
WORKDIR /var/lib/mcp-lab
USER 65532:65532
ENTRYPOINT ["mcp-lab"]
CMD ["server", "run"]
