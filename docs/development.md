# Development

The default product path is intentionally small: canonical MCP runtime, thin CLI, official tunnel-client and standard MCP clients.

## Local checks

~~~bash
python scripts/validate_manifests.py
python -m unittest discover -s tests -v
python -m compileall -q scripts tests apps/control-plane/src
git diff --check
~~~

After runtime import:

~~~bash
./bin/mcp-lab install
./bin/mcp-lab verify --expected-count 41
./bin/mcp-lab config validate
./bin/mcp-lab tunnel doctor
~~~

## Change workflow

1. Create a focused branch.
2. Update docs/roadmap.md and the relevant architecture/runbook.
3. Implement the smallest vertical slice.
4. Add unit and contract tests.
5. Run CI and secret scanning.
6. Open a PR with risks, test evidence and rollback notes.
7. Keep production changes separate from repository changes.

Do not use broad staging, reset, clean, force-push or history rewriting. The runtime migration script stages only exact imported paths.

## Test ownership

`test_control_cli.py` covers config, CLI and agent bindings; `test_docker_contract.py` covers image/mount/launcher contracts; `test_migration.py` covers exact selection and inactive staging; `test_candidate.py` covers snapshot integrity and catalogue parity; `test_runtime_verifier.py` covers MCP discovery; `test_validate_manifests.py` covers product version and compatibility manifests. CI checks action pins from parsed workflow YAML, with positive and negative fixtures. CI also runs real Compose mount isolation. Tests never constitute live runtime acceptance by themselves.

## SDK integration test

CI runs a real stdio MCP session with SDK 1.30.0 in a disposable virtual environment on the CI runner only. The synthetic server exercises two pages, opaque cursors, annotations/output schema and environment redaction; it rejects all tool calls. The SDK's `list_tools(params=PaginatedRequestParams(...))` API was checked against tag v1.30.0. No new product dependency or host virtual environment is introduced. Test-only transitive dependencies are resolved by pip, not the admitted production lock; this is protocol compatibility evidence, not release qualification. The verifier uses one total timeout for process/session/discovery and always redacts CONTROL_PLANE_API_KEY. See https://github.com/modelcontextprotocol/python-sdk/blob/v1.30.0/src/mcp/client/session.py.

The Dockerfile and CI workflow explicitly pin their Python versions. The redundant root `.python-version` host-tool hint is removed; no local pyenv/uv environment is required.
