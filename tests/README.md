# Tests

- test_control_cli.py: local config, Tunnel ID validation, key references and file permissions.
- test_migration.py: exact source selection, exclusions, candidate collision and symlink rejection.
- test_validate_manifests.py: version, compatibility and GitHub Action pins.

The real MCP server handshake and 41/42-tool catalogue are acceptance checks after the source import, not substitutes for unit tests.
