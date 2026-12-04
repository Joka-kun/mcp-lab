# Runtime import target

This directory receives the selector-defined canonical MCP runtime through the containerized migration pipeline.

The current migration stage is read-only. It verifies source-selector parity, pinned source hashes, module selection, Python syntax and Gitleaks without copying files or creating a virtual environment. The next migration stage will copy only approved runtime files and the pinned dependency lock into this directory, build the image, and run the exact MCP initialize/tools/list acceptance contract.

The Docker image installs runtime dependencies from runtime/requirements.lock during image build. No host or project-root .venv is created.

The import deliberately excludes project indexes, project registries, databases, workflow/task-tracking state, secrets, environment files, tunnel profiles, logs, caches, backups, generated deployment manifests and systemd state.

The source runtime is not refactored during import. Its current tool surface and environment-specific assumptions are qualified in later steps before production cutover.
