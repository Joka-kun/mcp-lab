# Contributing

MCP Lab is one product with explicit module boundaries. Changes should strengthen the shared architecture rather than introduce hidden coupling.

## Before changing code

1. Read the relevant architecture and module documentation.
2. Check the component manifest and qualification state.
3. Confirm the change does not expose secrets or runtime data.
4. Define observable behavior and tests before implementation.
5. Keep Beads, OpenSpec, Codebase Memory and Superpowers as the native owners of their respective domains; do not create replacement subsystems.

## Pull requests

- Keep changes focused and reviewable.
- Update contracts and documentation when behavior changes.
- Add or update unit, contract and integration tests.
- Pin dependencies and GitHub Actions to immutable versions.
- Include upstream provenance, license metadata and artifact checksums.
- Explain migration and rollback steps for stateful changes.
- Never combine unrelated production upgrades in one change.
- Never mark an upstream component qualified without native-operation and recovery evidence.

## Local validation

~~~bash
python -m pip install "uv==0.10.0"
uv lock --check
uv sync --locked --no-dev
uv run --locked python scripts/validate_components.py
uv run --locked python -m unittest discover -s tests -v
uv run --locked python -m compileall -q src tests scripts
uv pip check --python .venv/bin/python
git diff --check
~~~

When changing runtime dependencies, update `pyproject.toml` and regenerate `uv.lock` with the pinned uv 0.10.0 toolchain. Do not hand-edit package hashes or resolve a separate dependency set for tests.

CI must pass before merge. Production deployment is a separate, explicitly approved operation.
