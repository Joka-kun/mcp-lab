# Design

Claims resolve the requested workspace against registered projects: infer its project only when exactly one registration matches; leave unregistered workspaces standalone; reject an explicit project that does not match before changing ownership. Reclaim updates ownership metadata only, retaining the run's workspace/project/task bindings and configured resource memory.

Expose a read-only `dev_context` projection with `project_id` and bounded, safe handoff data needed to continue or submit work. Never return attempt tokens, local patch/file paths, or raw logs. Own-model and externally prepared Sky patches use the same MCP Lab patch-submission, worker verification, and review flow.

Allow an optional positive integer `memory_bytes` only in operator-owned test-profile configuration, pass it through to `start_run`, and reject invalid values. Do not add a model-supplied resource limit. Configure mini-PC `python-unit` for 1536 MiB; leave Broker caps and independent admission enforcement unchanged. Replace the first-512-characters-only failure excerpt with a bounded useful failure summary without exposing newly collected raw logs. Preserve standalone harness compatibility and the existing single project registry.

## Verification scope

Base commit `2435c04411e5c23b2a42dfcd2eca00af91b55e6337e58cc8c86ea356e54a8e4a`. Verify through the `python-unit` profile, strict OpenSpec validation, and independent review before publication. Keep the change open for bounded failure summaries and end-to-end rollout evidence.
