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
- GitHub Actions: full commit SHA pins recorded in versions/actions.lock.json.
- Python packages: exact versions and the imported runtime lockfile. Node.js and unrelated host developer tools are not MCP Lab runtime dependencies.
- Stateful upgrades require a current backup, restore rehearsal and explicit rollback decision.
