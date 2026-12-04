# Tests

- test_control_cli.py: local config, Tunnel ID validation, key references, verify-before-switch, SSH quoting and duplicate tunnel process detection.
- test_migration.py: exact source selection, exclusions, candidate collision, symlink rejection and pre-publish MCP acceptance.
- test_validate_manifests.py: version, compatibility and GitHub Action pins.

The migration command now performs the read-only MCP handshake before publishing. The exact 41/42-tool catalogue and business-specific read-only smoke tests remain recorded acceptance evidence, not substitutes for unit tests.
