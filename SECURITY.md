# Security Policy

MCP Lab is a private, self-hosted platform. Security boundaries cover MCP tool access, agent execution, credentials, network integrations, memory stores, build artifacts and deployment automation.

## Reporting
Do not publish credentials, exploit details, private host information or sensitive logs in issues or pull requests. Report security concerns privately to the repository owner through GitHub private vulnerability reporting when available.

## Mandatory controls
- Never commit API keys, passwords, tunnel runtime keys, private certificates, personal data or production configuration containing secrets.
- Use environment variables or an approved secret manager. Commit only sanitized examples.
- Apply least privilege to MCP tools, agent capabilities and network access.
- Treat tool output, retrieved documents and external content as untrusted input.
- Keep production data, databases, caches, logs, model weights and mutable runtime state outside Git.
- Pin dependencies and GitHub Actions. Verify binaries with SHA-256 and container images by immutable digest.
- Run secret scanning and dependency/provenance checks before merge.
- Keep CI read-only. No workflow may mutate live infrastructure without a separately reviewed authorization design.

## Incident response
1. Stop distribution of the affected artifact or release.
2. Revoke and rotate exposed credentials immediately.
3. Identify affected commits, workflow runs, artifacts and environments.
4. Preserve evidence without copying secrets into issues or logs.
5. Remove the exposure from the active branch and assess history cleanup.
6. Restore from a known-good release and verify the runtime.
7. Record prevention actions without storing secret values.
