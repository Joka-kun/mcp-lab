# Design

The overlay adds opt-in `node-test`, `rust-test`, and `mixed-test` profiles, each using its corresponding operator-provided SHA-256 image ID from `.env` and a fixed, installed Worker argv for an offline isolated test. Model input selects only a configured profile ID; it cannot supply an image, command, or argv. Reuse the existing non-empty/non-skipped-suite verification behavior. Exercise the real Broker verification, independent review, and merge flow against one disposable workspace.

## Qualification

Base e5f99329 with integration tree 6ec04171. Verify Compose merging, pinned images, empty and skipped suites, independent review and exact-tree publication within a disposable workspace.
