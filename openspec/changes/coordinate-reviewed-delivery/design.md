# Design: Coordinate reviewed delivery

## Context and goals

Base: `e5f99329b211894eb60000c44f36277ac17ce3e3b36324f90a8fc1a7420d19ab`. Coordinate only verified, independently reviewed candidates without weakening exact-tree evidence, workspace isolation, or explicit publication/deployment consent.

## Approach

Use `dev_queue` as the workspace-scoped source for a cursor-paged inventory of verified runs. Each entry binds workspace, run, base revision, tree and review verdict; deduplicate only matching base/tree, and report stale bases or conflicting review/tree evidence as actionable signals. Never return credentials, tokens, or secret-bearing configuration. Provide a separately paged preview containing only approved candidates and their evidence.

Integrate selected candidates in a disposable isolated workspace against the recorded base. Verify the resulting exact tree again before it can enter delivery; any changed tree invalidates prior review and requires fresh verification/review. Serialize coordination with a same-process live-claim guard so concurrent requests cannot both claim the same work. Reject tasks whose dependency/queue state is blocked; do not bypass the guard by force.

Main-branch and production progression require explicit gates with recorded evidence, confirmation, and a rollback plan. Production actions remain opt-in and separate from implementation or CI. Preserve current draft/publication safeguards.

## Trade-offs and staged delivery

Cursor pagination is stable only against the queue snapshot; stale/conflict signals prompt refresh rather than silently presenting a changing inventory. Keep implementation, hermetic unittest coverage, CI qualification, and rollout as separate stages. Rollout requires separate operator confirmation.
