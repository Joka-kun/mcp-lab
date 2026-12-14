## 1. Operator profiles

- [x] 1.1 Add the opt-in Compose overlay and `.env` configuration for the three exact SHA-256 image IDs without changing base defaults or allowlist.
- [x] 1.2 Configure fixed installed Worker argv for offline Node, Rust, and mixed-language tests, retaining empty/all-skipped suite failure.
- [x] 1.3 Verify and independently review the candidate through the real Broker, then publish the combined verified tree to a disposable local branch.

Local qualification on 2026-12-14 used four distinct sessions and ten unique Worker containers, including the combined mixed-profile run and review. Published fixture tree `5d10ab12b4e0528da119e32f0b51134fa64eeb75` matched the verified tree. Source HEAD and index were unchanged.
