# Runtime import target

This directory receives the selector-defined canonical MCP runtime through:

./bin/mcp-lab migrate-home-lab --apply --install --publish

The import is copy-only. It preserves current runtime modules and selected candidate modules byte-for-byte, records their SHA-256 values in SOURCE-MANIFEST.json, and installs pinned dependencies into the repository-local .venv. After a successful read-only MCP handshake, it also writes TOOL-CATALOGUE.json with the exact tool names, descriptions and input schemas for the accepted 41/42-tool profile.

The migration deliberately excludes project indexes, project registries, databases, workflow/task-tracking state, secrets, environment files, tunnel profiles, logs, caches, backups, generated deployment manifests and systemd state.

The source runtime is not refactored during import. Its current tool surface and environment-specific assumptions are qualified in later steps before production cutover.
