ARG PYTHON_BASE_IMAGE=python:3.12.16-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

ARG MCP_LAB_COMPONENTS_IMAGE=scratch

# Pinned Docker CLI client bundled into the primary image (client binary only;
# the raw Docker socket is never mounted). Digests are per architecture.
ARG DOCKER_CLI_VERSION=28.5.2
ARG DOCKER_CLI_AMD64_SHA256=ea90cfd12e1eeb12aa1c971741adb8bd4ed88e2a574eaac13f5029a1dbc6300d
ARG DOCKER_CLI_ARM64_SHA256=9e4f82996ab790724094475ebed33a736434bfe5d45231b676fef22ffb80044d
FROM ${MCP_LAB_COMPONENTS_IMAGE} AS component-seed

FROM ${PYTHON_BASE_IMAGE} AS build
ENV UV_PROJECT_ENVIRONMENT=/opt/mcp-lab/.venv \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /build
COPY pyproject.toml uv.lock ./
RUN python -m pip install --no-cache-dir uv==0.13.13 \
    && uv sync --locked --no-dev --no-install-project
COPY src ./src
COPY versions ./versions
RUN uv sync --locked --no-dev --no-editable

# Native components use a separate cache layer so unrelated Python changes do
# not repeat release downloads. Only binaries and receipts reach the final image.
FROM ${PYTHON_BASE_IMAGE} AS native-components
ENV PYTHONDONTWRITEBYTECODE=1 MCP_LAB_STATE_DIR=/bundle/.state
WORKDIR /bundle
COPY src/mcp_lab/__init__.py src/mcp_lab/artifacts.py src/mcp_lab/components.py src/mcp_lab/state.py ./mcp_lab/
COPY versions/components.lock.json ./versions/components.lock.json
RUN --mount=type=bind,from=component-seed,target=/seed <<'SH'
set -eu
mkdir -m 700 -p "$MCP_LAB_STATE_DIR"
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

# Pinned Docker CLI client: download, verify the per-architecture digest and
# extract only the docker client binary. The Docker daemon socket is never
# mounted into this image.
FROM ${PYTHON_BASE_IMAGE} AS docker-cli
ARG TARGETARCH
ARG DOCKER_CLI_VERSION
ARG DOCKER_CLI_AMD64_SHA256
ARG DOCKER_CLI_ARM64_SHA256
RUN <<'SH'
set -eu
python3 - <<'PY'
import hashlib
import io
import os
import sys
import tarfile
import urllib.request

version = os.environ["DOCKER_CLI_VERSION"]
arch = os.environ["TARGETARCH"]
mapping = {
    "amd64": ("x86_64", os.environ["DOCKER_CLI_AMD64_SHA256"]),
    "arm64": ("aarch64", os.environ["DOCKER_CLI_ARM64_SHA256"]),
}
if arch not in mapping:
    sys.exit(f"unsupported TARGETARCH: {arch}")
subdirectory, expected = mapping[arch]
url = f"https://download.docker.com/linux/static/stable/{subdirectory}/docker-{version}.tgz"
payload = urllib.request.urlopen(url).read()
actual = hashlib.sha256(payload).hexdigest()
if actual != expected:
    sys.exit(f"docker cli checksum mismatch: {actual} != {expected}")
with tarfile.open(fileobj=io.BytesIO(payload)) as archive:
    client = archive.extractfile("docker/docker").read()
os.makedirs("/docker-bin", exist_ok=True)
with open("/docker-bin/docker", "wb") as client_file:
    client_file.write(client)
os.chmod("/docker-bin/docker", 0o755)
print(f"bundled docker cli {version} for {arch} (sha256 {actual})")
PY
SH

FROM ${PYTHON_BASE_IMAGE} AS runtime
# Immutable build identity: the Git SHA build argument is stamped into the
# distribution; mcp_lab.build reports it without a Git subprocess.
ARG MCP_LAB_GIT_SHA=unknown
RUN apt-get update \
    && apt-get install -y --no-install-recommends git openssh-client \
    && rm -rf /var/lib/apt/lists/* \
    && printf 'mcp-lab:x:65532:65532:MCP Lab:/tmp:/bin/sh\n' >> /etc/passwd \
    && install -d -m 0700 -o 65532 -g 65532 /var/lib/mcp-lab/.state \
    && install -m 0600 -o 65532 -g 65532 /dev/null /var/lib/mcp-lab/.state/.keep
COPY --from=build /opt/mcp-lab/.venv /opt/mcp-lab/.venv
# Stdio clients share this read-only image. Compile the standard library
# and locked environment once, before the per-revision identity stamp.
RUN /opt/mcp-lab/.venv/bin/python -m compileall -q /usr/local/lib/python*/ /opt/mcp-lab/.venv/lib/
COPY --from=native-components /bundle/components /opt/mcp-lab/components
COPY --from=docker-cli /docker-bin/docker /usr/bin/docker
RUN printf '{"git_sha": "%s"}\n' "${MCP_LAB_GIT_SHA}" > /opt/mcp-lab/build.json
# Independent reviewer for the developer workflow: dev_review launches it in
# the isolated review checkout; it re-runs the unit suite and emits the verdict.
COPY --chmod=0755 scripts/review/mcp-lab-review /opt/mcp-lab-review/review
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
