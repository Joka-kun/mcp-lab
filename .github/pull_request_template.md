## Scope
- What behavior or module changes?
- Which contract or architecture boundary is affected?

## Verification
- [ ] Manifest validation passes.
- [ ] Unit and contract tests pass.
- [ ] Integration/acceptance tests run where applicable.
- [ ] Secret scan passes.
- [ ] Dependency provenance and license status are recorded.

## Safety
- [ ] No secrets, user data, caches, databases, logs or generated artifacts added.
- [ ] Source admission rules followed; no broad staging or history rewrite.
- [ ] Stateful migration and backup requirements documented.
- [ ] Production impact is explicit; CI does not deploy.

## Rollback
- Previous known-good version or commit:
- Rollback procedure:
- Data restore required? Yes / No

## Evidence
- Test run links:
- Artifact checksums / image digests:
- Remaining risks or open gates:
