# MCP Lab roadmap

Updated 2026-12-17 · [Changelog](CHANGELOG.md) · [Architecture](docs/architecture.md)

## Current milestone · 0.3.0

- [x] Agent workspace context, task dependencies and bounded code navigation.
- [x] Durable checkpoints, leases and recovery across chats.
- [x] Independent review and exact-tree integration for compatible runs.
- [x] Stable workspace identity and private Beads/OpenSpec store migration.
- [x] Owner-controlled update previews, durable outcomes and rollback.
- [x] Opt-in Node, Rust and mixed-language verification profiles.
- [x] Multilingual onboarding and public metadata checks.

The [release changelog](CHANGELOG.md) lists the shipped interfaces. Release and
production qualification are tracked separately from implementation. The
private operator journal holds deployment receipts and rollback details.

## Unreleased

- [x] Add Beads 1.4.0 to the trusted Linux version catalog for opt-in staging.
  Keep 1.3.4 as the default until the operator qualifies the one-way store migration.
- [x] Pin uv 0.13.16 for source installs, Docker, CI and releases without changing `uv.lock`.
- [x] Reject unknown `dev_claim` arguments before claiming a task or recording a run.
- [x] Continue verified and other runs from their original Beads issue,
  with review, revision, approval and evidence shown separately from task status.
- [x] Check native readiness before claiming Beads work, release failed
  first admissions and distinguish waiting for a patch from active verification.
- [x] Preserve explicit Worker resource limits in one-shot Beads intake and
  document opt-in CPU tiers without changing deployment defaults.
- [x] Return actionable MCP errors for workspace file refusals and expose
  the accepted `dev_read_file` revisions (`head` and `worktree`) in its schema.
  Keep native Git diagnostics out of workspace tool responses in every profile.
- [x] Explain how to submit a changed patch without first retrying the saved
  candidate; report active verification through `dev_results`.
- Latest shared CI on main (`23610a0`, run `49862282718`): 1,444 tests, 3 skipped; the previous local snapshot (1,289/2) is superseded. The skips require a non-interactive
  sudo broker and a configured pinned Beads binary, respectively.
- Isolated Docker Worker qualification: all 77 orchestrator tests passed,
  including process-death recovery. Full container suite ran 1,287 tests
  with 12 environment-dependent skips. Production was unchanged.

- [x] Order `workflow list` and `dev_queue` receipts by last activity, counting
  each run once even after repeated updates.
- [x] Read Core and Broker status from a single Compose snapshot while keeping
  the live Core probe separate.
- [x] Look up project bindings by workspace in `dev_workspace_context` and
  new `dev_claim` requests without sorting the registry.
- [x] Preserve run and event history when adding the schema v10 workspace
  and event indexes. Resolve current worker image permissions on each call
  and drop the redundant per-cycle budget cache.
- [x] Validate skipped Beads search rows but build previews and hash descriptions
  only for the requested page.
- [x] Run local CI `all` once against a single SHA-stamped Compose build;
  check both lifecycle scripts and tag only the tested image ID.
- [x] Keep local Beads completion tied to the exact reviewed artifact and
  preserve review evidence after the task is closed.
- [x] Guard sensitive file directories and require the full MCP profile
  before persisting a Git merge plan.
- [x] Qualify local CI only for the published head on its sole approved base
  with at least one successful test.
- [x] Keep local publication retries read-only, preserve exact branch names
  and verify the resulting local merge ref before reporting success.
- [x] Retain the newest candidate through temporary admission refusals and
  Beads readiness changes; preserve already generated patches on retry and
  never return the previous verified result for a different submission.
- [x] Keep store migration reversible through SQLite and filesystem failures;
  preserve live migration receipts and reject incompatible registry restores.
- [x] Rehearse registry and native Beads recovery for both embedded layouts
  and report the backup destination reset required after native restore.

- [x] Avoid scanning all workflow history for a candidate queue watermark
  when recent events suffice, without changing existing cursors or schema.
- [x] Use the existing event index for unfinished queue pages without changing
  pagination or schema. Parse `.env` once per host `status` or `doctor` call.
- [x] Give new chats one Beads workflow: discover overlapping work, help its
  owner or resume the same task, and verify compatible integration candidates
  separately. Show first-task provisioning guidance on an empty workspace.
- [x] Keep automatic worker CPU budgets within the detected quota, while
  allowing one standard worker when at least one CPU is available.
- [x] Estimate additional Worker slots by approved profile in an optional
  queue view, distinguishing missing observations from exhausted resources.
- [x] Record validated limits and launcher timing in existing private Broker
  audit rows without changing Worker admission or inferring resource usage.
- [x] Refill the worker queue without rescanning a saturated backlog and
  reserve aggregate capacity for workers still staging their checkout.
- [x] Account fractional CPU requests exactly in queue and Broker budgets
  (100 × 0.13 fits in 13 CPUs), independently of Docker's effective quotas.
- [x] Specify when a CPU-wide job can pause queue refills. The default of
  zero keeps backfill unlimited.
- [x] Reduce repeat reads in host diagnostics and receipt counts without
  changing how unreadable directories and symlinked receipts are handled.
- [x] Reuse the lightweight version probe during CLI startup without building
  the full parser or recomputing an explicitly configured environment path.

- [x] Prepare the Scout runtime only when a native coverage or graph query
  will run; status-only requests still check the binary, receipt and Git.
- [x] Skip unused diff statistics in workspace orientation while
  retaining exact Git freshness and Scout coverage checks.
- [x] Reuse the validated change directory for OpenSpec artifact reads and
  writes, including spec deltas, and reject a moved destination before write.

- [x] Compare exact candidate changes with committed HEAD and requeue an
  eligible stale candidate on the same Bead. Keep previous approvals historical
  and require verification and review on the new base.
- [x] Refuse automatic Compose rollback before moving state or starting the
  baseline when private Beads stores or migration receipts are not backed up.

## Next qualification

- Reconcile existing workflow backlog before starting more parallel work: 205/205 candidates are stale relative to registered checkout `6be7d09b` (itself 104 commits behind main `23610a0c`); 183 unfinished runs, 168 without a saved draft, and no active/queued workflows. Historical approvals are not publish permission. Track in Beads `mcplab-e42af65673967c2c`; preserve history and requeue only with fresh verification and review.

- Upstream qualification is already tracked in Beads `mcplab-c744743a80847476`: evaluate OpenSpec 2.4.1, Codebase Memory 0.13.0 and Superpowers 7.1.0 in disposable copies. Keep Beads 1.3.4 as default; Beads 1.4.0 remains opt-in because its schema migration is one-way and the Linux amd64 x86-64-v3 compatibility issue remains open upstream (#8779). The current mini-PC supports v3, but the universal deployment target may not. Codebase Memory 0.13.0 requires a full reindex and has an open Linux symlink-path installer regression (#3337); the current `/home/core/.local/bin` is not symlinked, but qualification must include symlinked paths. Do not adopt OpenSpec's beta dedicated-store feature as a replacement for `spec_storage` without parity tests.

- Broker idle healthcheck: same-image isolated A/B (20 × 1s samples, 0.1 CPU) measured 2s = 2.43%, 5s = 1.15%, no probe = 0.00%. Candidate: 5s interval / 12 retries preserves the nominal ~60s failure window. Tracked in Beads `mcplab-0c41166691606691` and draft PR #308; fault-injection passed, full CI pending. Production unchanged.

- Compare v10 queue reads and write costs on representative datasets.
  Keep a pre-migration snapshot: v9 cannot open a v10 registry.
- Exercise real cross-chat interruptions and recovery over a shared transport.
- Qualify mixed-language workloads and resource limits on additional hosts.
- Rehearse a full backup restore on a separate machine.
- Rehearse guarded Compose rollback with private Beads stores on a separate
  deployment.
- Qualify additional operating systems before claiming platform support.
- Keep owner-only update permissions and recovery checks covered in deployment
  rehearsals.
- Qualify the single Compose snapshot used by host `status` and `doctor`
  on a live stack and with an unavailable daemon.

## Architecture commitments

Git owns source history. Beads owns engineering tasks and dependencies. OpenSpec
owns requirements. Codebase Memory provides revision-bound navigation.
MCP Lab owns the control plane, access policy, execution receipts and recovery.
Production updates require a separate owner confirmation.

See [agent navigation](docs/agent-navigation.md), [delivery](docs/mcp-workflow.md)
and [operator updates](docs/self-update.md).
