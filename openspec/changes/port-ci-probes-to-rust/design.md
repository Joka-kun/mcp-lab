## Context

Base ad41a1f74. Exercise the exact selected Rust binary over stdio in disposable roots.

## Decisions

Keep independent input and permission vectors outside application code. Check both valid and invalid responses, schemas, exact values and filesystem effects. Verify the pinned native executable before cross-checking the same store. Interrupt a pending mutation before consuming a reply.

## Risks

Native isolation support varies by runner. Distinguish an unavailable environment from a passing lifecycle test. Keep operator state out of tests.
