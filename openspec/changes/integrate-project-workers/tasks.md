## 1. Integration
- [x] 1.1 Discover approved Worker results for one registered workspace.
- [x] 1.2 Rebuild and combine verified trees with Bead provenance.
- [x] 1.3 Test isolation, digest, drift, duplicate trees and conflict rejection. Document operator use.
- [x] 1.4 Run automatic refresh per workspace in Compose with private atomic output.

## Local evidence

Base `4c29d295b`. Rust 1.99.1 fmt and Clippy passed. Cargo ran 336 tests successfully with 11 ignored. Strict OpenSpec validation passed 38 items. Compose E2E launched a real Worker and audited four operations. The independent watcher automatically combined two seeded v12 approvals into the expected Git tree. This verifies patch generation, not execution of a new test profile on the combined tree.
