# Development

MCP Lab is developed as a standalone product. Its own Git history, OpenSpec changes, tests, CI evidence and official upstream documentation are the sources of truth. Do not use an installed Home Lab, a host-global toolchain or an external project registry as a development prerequisite.

## Local checks

Run the standard-library validators and test suite from the repository root:

```sh
python scripts/validate_manifests.py
python scripts/validate_developer_ecosystem.py
python -m unittest discover -s tests -v
git diff --check
```

CI additionally downloads the exact pinned OpenSpec 2.3.0 release artifact, validates all active OpenSpec changes, verifies the universal Python hash lock and Linux amd64/arm64 wheel availability, exercises MCP STDIO compatibility, builds and smoke-tests the Core image, and checks the resolved Compose mount/credential boundary. Do not install an unpinned global copy of OpenSpec to reproduce CI.

## Change workflow

1. Confirm the repository, branch, current HEAD and worktree state.
2. Create or update an OpenSpec change for significant behavior or architecture work.
3. Update the repository-root ROADMAP.md and the relevant architecture/runbook documentation.
4. Write focused tests before implementation; verify the failing behavior before fixing it.
5. Keep changes small and preserve independent upstream ownership.
6. Run the local validators and relevant tests.
7. Require CI and Secret Scan to pass on the exact commit being reviewed.
8. Record measured performance and security evidence; distinguish measurements from estimates.
9. Keep production deployment and external infrastructure changes separate from repository work.

Do not use broad staging, reset, clean, force-push or history rewriting. Prefer a dedicated branch/worktree for parallel agents. Never overwrite another agent's uncommitted or newly published work.

## Test ownership

- `tests/test_control_cli.py`: configuration, secret handling, operator CLI and agent bindings.
- `tests/test_core_server.py`: canonical MCP Core behavior and tool contracts.
- `tests/test_dependency_lock.py`: reproducible Python dependency lock.
- `tests/test_developer_ecosystem_manifest.py`: pinned Beads/OpenSpec/Codebase Memory/Superpowers metadata.
- `tests/test_docker_contract.py`: Dockerfile, Compose, launcher, image and mount/security contracts.
- `tests/test_documentation_contract.py`: active documentation must not resurrect retired migration workflows.
- `tests/test_fetch_pinned_artifact.py`: HTTPS artifact download, checksum and safe archive-member extraction.
- `tests/test_runtime_verifier.py`: MCP initialize/tools/list verification without invoking tools.
- `tests/test_validate_manifests.py`: product version and compatibility manifests.

CI also parses workflow YAML to validate immutable action pins and performs native Compose integration checks. Tests prove only the contracts they actually exercise; they do not prove a clean-host installation, a live ChatGPT tunnel or full Developer/Infrastructure product acceptance.

## MCP SDK compatibility

CI runs a real STDIO client session using the pinned MCP SDK 1.30.0 in a disposable CI-only environment. The compatibility fixture exercises pagination, cursors, annotations/output schema and environment redaction while rejecting tool execution. A separate set of tests exercises the actual MCP Lab Core using SDK 2.3.0. Test-only dependencies are not added to the product runtime lock.

The current Core exposes two read-only tools: `health` and `capabilities`. Do not describe this as a completed infrastructure or Developer tool catalogue.

## Product scope and qualification

The Core image is intentionally small and does not contain Beads, OpenSpec, Codebase Memory or Superpowers. Their pinned versions are described by `versions/developer-ecosystem.lock.json`; product installation and native end-to-end workflows remain open until MCP Lab installs and qualifies them itself.

A successful manifest check, artifact download, `--version` command or CI image build is not end-to-end qualification. Release claims require clean-room install, real upstream workflows, authorization/security tests, backup/restore/rollback and measured performance evidence.
