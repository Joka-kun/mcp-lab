# Tasks — backup/restore one-command UX and honest host diagnostics

- [x] 1. Establish the backup/restore root cause: state root owned by the
  container identity (65532:65532, 2710) vs host CLI ownership checks; host
  CLI never reads the deployment `.env`. (evidence: this change's design.md)
- [x] 2. Add default backup directory, backup IDs, `list`, disk-space and
  schema checks to `mcp_lab.backup`. (evidence: tests/test_backup.py)
- [x] 3. Orchestrate `restore`: verify-first, save current state, maintenance
  barrier, registry/runs/CBM restore, ownership, partial-failure recovery,
  confirmation. (evidence: tests/test_backup.py)
- [x] 4. Delegate state operations to the Core container when the state root
  is container-owned; keep local execution for host-owned state.
  (evidence: tests/test_backup.py DelegationTests)
- [x] 5. Wire `backup create|list|verify`, top-level `restore <id>` and the
  delegation into the CLI. (evidence: tests/test_cli.py, manual local E2E)
- [x] 6. Layer host `status`: host / container runtime / developer components,
  honest Core+Broker reachability, container-aware `developer_profile_status`.
  (evidence: tests/test_diagnostics.py)
- [x] 7. Make `doctor` explain checks, location, warnings, severity and action.
  (evidence: tests/test_diagnostics.py DoctorTests)
- [x] 8. Limited optimization audit of touched modules; remove only real
  duplication/subprocess waste. (evidence: removed the duplicate
  `service_running("mcp")` probe in host_status_snapshot)
- [x] 9. Regression tests for backup, restore, diagnostics and failure
  handling; full suite green from the 789-passed/2-skipped baseline.
  (evidence: 808 tests, OK skipped=2; +19 in test_backup/test_diagnostics)
- [x] 10. Update BACKUP_RESTORE, QUICKSTART, TROUBLESHOOTING, README,
  docs/recovery, CHANGELOG, ROADMAP. (evidence: docs diff in PR #189)
- [x] 11. Clean-VM E2E from the published release incl. one-command
  backup/restore and update/rollback smoke. The v0.2.4 E2E surfaced two
  post-release layered-status defects (container-scope `deployment_present`,
  fixed in v0.2.5; Codebase Memory `PermissionError`, fixed in v0.2.6). The
  final v0.2.6 E2E passed fully (GUEST_EXIT=0, `E2E PASS`): install → MCP
  cycle (review approved, publish, complete) → backup create/list/verify/
  restore (pre-restore save present) → fault-injected update with automatic
  rollback (audit `rolled_back`) → re-run update → idempotent re-install →
  uninstall keeping state. (evidence: ROADMAP §1 v0.2.6 entry, session report)
- [x] 12. One PR, green CI + Gitleaks, tag v0.2.4, verified wheel +
  SHA256SUMS, clean install from the release. (evidence: ROADMAP §1, PR #189,
  release v0.2.4 wheel SHA-256 98faaa51…af459 verified locally)