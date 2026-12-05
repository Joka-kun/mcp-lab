ARG PYTHON_BASE_IMAGE=python:3.12.16-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

ARG MCP_LAB_COMPONENTS_IMAGE=scratch
FROM ${MCP_LAB_COMPONENTS_IMAGE} AS component-seed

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
RUN --mount=type=bind,from=component-seed,target=/seed <<'SH'
set -eu
if [ -d /seed/opt/mcp-lab/components ]; then
    export MCP_LAB_BUNDLED_COMPONENTS_DIR=/seed/opt/mcp-lab/components
fi
python - <<'PYTHON'
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from shutil import copy2

from mcp_lab.artifacts import install_component

root = Path.cwd()
local = root / ".state/components"
seed = Path("/seed/opt/mcp-lab/components")
components = ("beads", "openspec", "codebase-memory")
manifest = root / "versions/components.lock.json"

def bundle(component):
    print(f"Preparing {component}", flush=True)
    binary = install_component(root, component, manifest_path=manifest)
    installed = binary.parent.parent
    source = seed if installed.is_relative_to(seed) else local
    target = Path("/bundle/components") / installed.relative_to(source)
    (target / "bin").mkdir(parents=True)
    copy2(binary, target / "bin" / binary.name)
    copy2(installed / "install.json", target / "install.json")
    print(f"Bundled {component}", flush=True)

with ThreadPoolExecutor(max_workers=len(components)) as executor:
    for _ in executor.map(bundle, components):
        pass
PYTHON
chmod -R a+rX,a-w /bundle/components
SH

FROM ${PYTHON_BASE_IMAGE} AS runtime
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && install -d -m 0700 -o 65532 -g 65532 /var/lib/mcp-lab/.state \
    && install -m 0600 -o 65532 -g 65532 /dev/null /var/lib/mcp-lab/.state/.keep
COPY --from=build /opt/mcp-lab/.venv /opt/mcp-lab/.venv
COPY --from=native-components /bundle/components /opt/mcp-lab/components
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
