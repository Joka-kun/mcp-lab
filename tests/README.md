# Tests

- test_control_cli.py: local config, Tunnel ID validation, key references, verify-before-switch, SSH quoting and duplicate tunnel process detection.
- test_migration.py: exact source selection, exclusions, candidate collision, symlink rejection, pre-publish MCP acceptance and Gitleaks-scanned tool-catalogue snapshot creation.
- migration dry-run: source parity, toolchain, compile and secret-scan checks run in a temporary directory without writing runtime state.
- test_validate_manifests.py: version, compatibility and GitHub Action pins.

The migration command now performs the read-only MCP handshake and stores the accepted 41/42-tool schema snapshot before publishing. Business-specific read-only smoke tests remain separate acceptance evidence, not substitutes for unit tests.
