# Tasks — universal install and deployment lifecycle

- [x] 1. Audit the repository for hidden machine dependencies; confirm `src/`
  is generic and the machine surface is isolated behind the opt-in override
  and gitignored identity files. (evidence: audit report, commits before 129a83ee)
- [x] 2. Add the `./mcp-lab` root wrapper (POSIX sh, pinned uv runtime).
  (evidence: commit 129a83ee)
- [x] 3. Implement `mcp_lab.deploy` lifecycle (install/start/stop/restart/
  update/logs/uninstall) over fixed-argv compose invocations and wire the CLI.
  (evidence: commit 129a83ee, tests/test_deploy.py 13 tests)
- [x] 4. Add the generic `broker` service to `compose.yaml` with identical-path
  state-root bind, socket group and staging GID; keep the deployment host override
  merging cleanly. (evidence: `docker compose config` base + override OK)
- [x] 5. Ship `.env.example` and document every variable. (commit 129a83ee)
- [x] 6. Make the state root work with or without root (`MCP_LAB_STATE_GID`,
  `sudo -n` probe, group fallback). (commits 129a83ee, 702665fb)
- [x] 7. Make the test suite hermetic (fresh 0700 state dir per test); remove
  the 12 environment errors. (commit 129a83ee)
- [x] 8. Documentation set: QUICKSTART, INSTALL, CONFIGURATION, UPGRADE,
  BACKUP_RESTORE, TROUBLESHOOTING, LICENSE, CHANGELOG, README quick path,
  release workflow. (commit 702665fb)
- [x] 9. Verify `./mcp-lab install` from a fresh clone on a Docker host.
  (evidence: clean-clone run, see verification.md)
- [ ] 10. Qualify paired Core/Broker update and rollback on a disposable two-service
  deployment, including rollback compatibility of the selected Compose configuration.
- [x] 11. From base d5e88b802, bootstrap schema 12 in Rust. Check empty live lists, permissions, refusal to overwrite, Compose and CI.

Fresh clone f01dcbfe, Linux amd64. The installer returned an empty workspace list.
MCP stdio returned empty workspace and project lists and ready Core and state.
Compose E2E used the Rust initializer and passed the Worker audit and integration
checks. The local Rust suite passed 337 tests with 11 ignored.
