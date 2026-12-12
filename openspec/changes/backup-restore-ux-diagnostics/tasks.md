# Tasks — backup/restore one-command UX and honest host diagnostics

- [ ] 1. Establish the backup/restore root cause: state root owned by the
  container identity (65532:65532, 2710) vs host CLI ownership checks; host
  CLI never reads the deployment `.env`. (evidence: this change's design.md)
- [ ] 2. Add default backup directory, backup IDs, `list`, disk-space and
  schema checks to `mcp_lab.backup`. (evidence: tests/test_backup.py)
- [ ] 3. Orchestrate `restore`: verify-first, save current state, maintenance
  barrier, registry/runs/CBM restore, ownership, partial-failure recovery,
  confirmation. (evidence: tests/test_backup.py)
- [ ] 4. Delegate state operations to the Core container when the state root
  is container-owned; keep local execution for host-owned state.
  (evidence: tests/test_backup.py, tests/test_deploy.py)
- [ ] 5. Wire `backup create|list|verify`, top-level `restore <id>` and the
  delegation into the CLI. (evidence: tests/test_cli.py)
- [ ] 6. Layer host `status`: host / container runtime / developer components,
  honest Core+Broker reachability, container-aware `developer_profile_status`.
  (evidence: tests/test_status.py)
- [ ] 7. Make `doctor` explain checks, location, warnings, severity and action.
  (evidence: tests/test_diagnostics.py)
- [ ] 8. Limited optimization audit of touched modules; remove only real
  duplication/subprocess waste. (evidence: diff review)
- [ ] 9. Regression tests for backup, restore, diagnostics and failure
  handling; full suite green from the 789-passed/2-skipped baseline.
  (evidence: unittest discover output)
- [ ] 10. Update BACKUP_RESTORE, QUICKSTART, TROUBLESHOOTING, README,
  docs/recovery, CHANGELOG, ROADMAP. (evidence: docs diff)
- [ ] 11. Clean-VM E2E from the published v0.2.4 release incl. one-command
  backup/restore and update/rollback smoke. (evidence: verification.md)
- [ ] 12. One PR, green CI + Gitleaks, tag v0.2.4, verified wheel +
  SHA256SUMS, clean install from the release. (evidence: ROADMAP §1)