# Versioning and release policy

Each component has separate values for latest stable, installed, candidate, qualified and production-active versions.

- **Latest stable:** newest upstream non-prerelease release verified from its authoritative source.
- **Installed:** version observed in a named environment.
- **Candidate:** version being evaluated in isolation.
- **Qualified:** version that passed the defined compatibility and security checks.
- **Production active:** version explicitly promoted and verified in the target runtime.

## Update procedure
1. Discover the upstream release and confirm it is stable, not an alpha, beta or release candidate.
2. Verify provenance and exact artifact identity.
3. Record the candidate and checksum.
4. Install into an isolated environment.
5. Run dependency, contract, integration, performance and recovery checks.
6. Review license and security advisories.
7. Mark qualified only when all required gates pass.
8. Promote separately with explicit approval.
9. Verify the running version and retain a tested rollback target.

## Artifact integrity
- Binary archives: exact filename, platform and SHA-256.
- Container images: immutable digests, never floating tags in production.
- GitHub Actions: full commit SHA pins in the workflow YAML itself; no duplicate lock file.
- Python packages: exact versions and the imported runtime lockfile. Node.js and unrelated host developer tools are not MCP Lab runtime dependencies.
- Stateful upgrades require a current backup, restore rehearsal and explicit rollback decision.


## Container base qualification

The greenfield Core image pins Python 3.12.16 slim Bookworm by multi-architecture manifest digest. This is the candidate product runtime; production promotion remains separate and requires clean-install, Core STDIO, Developer Ecosystem, security, recovery and performance acceptance. The former Python 3.12.3 / SDK 1.30.0 runtime is retained only as an external legacy baseline, not an import target.

The image pins official tunnel-client v0.0.20 and Gitleaks 8.30.1 release archives by per-architecture SHA-256. CI has built and smoke-tested linux/amd64. The arm64 checksums are recorded, but an arm64 image build is still pending. See [stack.lock.json](../versions/stack.lock.json).

## Manifest ownership

`versions/stack.lock.json` records required product components, `versions/compatibility.json` records tested constraints and open gates; GitHub workflow YAML is the sole source of CI action pins. Run `python scripts/validate_manifests.py` after edits. Do not record an unverified checksum or unrelated host tool.

CI parses both `.yml` and `.yaml` workflows with its existing Ruby YAML parser, checks step and reusable-workflow `uses` references for full 40-character commit SHA pins, and rejects conflicting pins for the same action reference. Floating refs, local actions and Docker action references are not supported by this policy until explicitly reviewed. Dependabot can propose updates directly to workflow pins. The separate Python manifest check covers product and compatibility manifests, not workflow pins. Review upstream provenance and the diff before approving updates; a SHA pin alone does not establish trust.

The product image installs admitted runtime dependencies with pip and hash-pinned `runtime/requirements.lock`. The old host uv pin and unused root Python packaging manifest are not part of the product. No host uv installation is required. Historical evidence remains in Git history.

The standard-library manifest validator is the sole executable structural contract. The redundant JSON Schema file was removed because it was not applied to manifest data; its required-field, type and date constraints now run directly in validation, including duplicate-key and per-architecture checksum checks. No schema-validator package is required. This validates recorded metadata, not upstream release authenticity.

The executable Dockerfile remains the source of build behavior; CI cross-checks its Python base image, binary release versions and both architecture checksums against the recorded component manifest. Hard-coded copies of these checksums in tests were removed. The repository-only validator is not included in the Docker image; its input manifests are not runtime files. This is a consistency check, not an independent provenance verification.
