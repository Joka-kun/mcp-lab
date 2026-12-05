# MCP Lab — ROADMAP

**Updated:** 2026-12-05  
**Product direction:** Standalone self-hosted AI developer + infrastructure platform  
**Canonical task tracker:** Beads (MCP Lab workspace bootstrap pending)  
**Latest verified baseline:** PR #44 (93 tests), PR #49 (93 tests) and PR #53 (92 tests) passed CI and Secret Scan.
**Integration anchor:** `fix/codebase-process-group-cleanup` (PR #56; targeted CI/Secret Scan reruns still produced zero workflow steps).  
**Current working branch:** `fix/openspec-archive-scan-bounds-final-20261205` (PR #111, stacked on PR #95 → PR #92 → PR #75).  
**Parallel work:** PR #29 (CLI lazy imports), #75 (shared bounded process runner), #92 (registered workspace resolver), #95 (OpenSpec lifecycle), #111 (bounded archive scan), #104 (exact Scout coverage contract), #97 (generated-artifact ignore policy), #48 → #57 (installer hardening).  
**Unverified heads:** PRs #75, #92, #95, #97, #111 and #101; recent implementation-stack CI/Secret Scan attempts ended before runner assignment (`runner_id=0`, zero steps and no job logs). No exact-head tests or scans are claimed.  
**Draft PR stack:** #75 — shared bounded process runner; #92 — registered workspace resolver; #95 — OpenSpec lifecycle adapter; #111 — bounded archive scan; #104 — exact Scout coverage contract; #97 — generated-artifact ignore policy (parallel on #75).

This is a milestone/status view, not a duplicate task tracker. Beads will own task dependencies after MCP Lab bootstraps its own verified local workspace.

## Current engineering cycle — bounded OpenSpec archive inspection

- PR #92 centralizes canonical workspace-ID resolution in `mcp_lab.state.resolve_workspace`; Codebase Memory delegates to the same resolver.
- PR #95 adds the bounded OpenSpec lifecycle on registered workspace IDs and the shared `mcp_lab._process` runner. It uses fixed native commands, explicit archive confirmation, symlink/hard-link protections and a disposable-copy archive smoke.
- PR #95's 29 adapter tests now have explicit `changes/` and `specs/` fixture roots; the earlier tests referenced missing fixture attributes and this is corrected on the PR #95 branch.
- PR #111 adds a 4,096-entry / 32-level archive delta-tree inspection budget, deterministic sorted filesystem-identity snapshots and two regression tests. The stacked adapter suite contains 31 test methods; oversized trees are rejected before binary lookup.
- Archive scanning is streaming: it does not materialize a directory listing, and the number of visited entries plus pending directory depth is bounded.
- The child process uses a fixed system PATH; a regression test ensures caller-controlled PATH and unrelated secrets are not inherited.
- PR #104 is the canonical exact Scout coverage-response child stacked on PR #111; it requires exact totals, complete non-paginated responses and one-to-one requested/returned paths. Duplicate branches #101 and #109 are closed.
- Repeated PR #75/#92/#95/#111 hosted CI and Secret Scan attempts have failed before runner assignment (`runner_id=0`, no steps); no suite or scan ran on those exact heads. The workflows are active; hosted runner provisioning remains blocked.
- CI's MCP STDIO smoke validates all six canonical tools with a runner-local state directory; the previous two-tool expectation was stale and has been corrected.
- Strict OpenSpec validation, the full unit suite, scratch archive smoke and Secret Scan remain unverified on the latest stacked head. Keep PRs in Draft until hosted runners execute them.
- No tracked files were deleted: the hygiene audit found no tracked cache, database, log, downloaded binary or build artifact proven unused. Dead code and duplicate documentation were removed instead.

## Cleanup policy

- Keep only files with an active implementation, test, CI, product, architecture, security or operational purpose.
- Do not delete useful ADRs, upstream provenance, acceptance criteria or roadmap history merely to reduce file count.
- Keep generated state, caches, downloaded binaries, credentials and model artifacts outside Git.
- Remove obsolete files only after checking all source, test, workflow and documentation references.

## Update policy

After every project-changing request/session, update the exact branch baseline, CI evidence, actual component qualification state, blockers and next actions. Never mark planned or partially checked work complete.
