# Development

The verified baseline is recorded in versions/stack.lock.json. Use exact versions from the lock manifest rather than floating latest tags. Repository validation and the initial contract core use Python standard-library tooling only; no application framework has been selected prematurely.

## Local checks
~~~bash
python scripts/validate_manifests.py
python -m unittest discover -s tests -v
python -m compileall -q scripts tests packages apps services
git diff --check
~~~

## Change workflow
1. Create a focused branch.
2. Read the architecture and relevant module contract.
3. Write or update an OpenSpec change for non-trivial behavior.
4. Implement the smallest vertical slice.
5. Add unit and contract tests.
6. Review the diff for secrets and generated files.
7. Open a pull request with risks, test evidence and rollback notes.
8. Merge only after required checks pass.

Before importing existing implementation, inspect its working-tree state, ownership, license, dependencies and tests; scan proposed source for secrets; exclude runtime data; map public interfaces to platform contracts; preserve the original source snapshot until acceptance.

Bulk copy, destructive sync and history rewriting are prohibited during initial consolidation.
