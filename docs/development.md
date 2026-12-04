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
