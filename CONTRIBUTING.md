# Contributing

MCP Lab is one product with explicit module boundaries. Changes should strengthen the shared architecture rather than introduce hidden coupling.

## Before changing code
1. Read [architecture](docs/architecture.md) and [development](docs/development.md).
2. Check the version and compatibility manifests.
3. Confirm the change does not expose secrets or runtime data.
4. Define expected behavior and tests before implementation.

## Pull requests
- Keep changes focused and reviewable.
- Update contracts and documentation when behavior changes.
- Add or update unit, contract and integration tests.
- Pin dependencies and GitHub Actions to immutable versions.
- Include upstream provenance, license metadata and artifact checksums.
- Explain migration and rollback steps for stateful changes.
- Never combine unrelated production upgrades in one change.

## Local validation
~~~bash
python scripts/validate_manifests.py
python -m unittest discover -s tests -v
python -m compileall -q scripts tests apps/control-plane/src
git diff --check
~~~

CI must pass before merge. Production deployment is a separate, explicitly approved operation.
