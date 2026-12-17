# Design

Claims resolve the requested workspace against registered projects: infer its project only when exactly one registration matches; leave unregistered workspaces standalone; reject an explicit project that does not match before changing ownership. Reclaim updates ownership metadata only, retaining the run's workspace/project/task bindings and configured resource memory.

Expose a read-only `dev_context` projection with `project_id` and bounded, safe handoff data needed to continue or submit work. Never return attempt tokens, local patch/file paths, or raw logs. Own-model and externally prepared Sky patches use the same MCP Lab patch-submission, worker verification, and review flow.

Allow an optional positive integer `memory_bytes` only in operator-owned test-profile configuration, pass it through to `start_run`, and reject invalid values. Do not add a model-supplied resource limit. Configure deployment host python-unit for 3072 MiB total (formerly 1536 MiB declared plus a hidden 1536 MiB Docker allowance); remove the blanket Docker addition and allow an operator-owned independent review budget. Preserve independent admission enforcement. Replace the first-512-characters-only failure excerpt with a bounded useful failure summary without exposing newly collected raw logs. Preserve standalone harness compatibility and the existing single project registry.

## Verification scope

Base commit `2435c04411e5c23b2a42dfcd2eca00af91b55e6337e58cc8c86ea356e54a8e4a`. Verify through the `python-unit` profile, strict OpenSpec validation, and independent review before publication. Keep the change open for bounded failure summaries and end-to-end rollout evidence.

## Continuation after PRs 195 and 196

On the deployed revision, a completed run with approved review, recorded PR and Beads outcome still suggested `dev_submit_patch`. Derive a next step from the current run. A completed or active run calls for inspecting results. Verified work with no matching approval needs review. Approved unpublished work goes to preview. A caller that does not own the active attempt cannot mutate it. The existing claim path is the only way to recover ownership. Context never grants a lease or publishes. Do not copy tokens into advice.

Keep component information request-scoped. The pinned manifest and native activation receipts remain authoritative. Preserve digest verification, ownership checks and the distinction between qualification, installation and integrity. Measure cold and warm status separately.

Base `df95eb4ab96aa6852b2ed9dc76367d0cf3532e708a2a3f0970683114cde10122`. Follow-up task `mcplab-a08d797f3381a3ca`. Check lifecycle transitions, identity changes, status accuracy, standalone runs and contract tests through `python-unit` and independent review.
