## 1. Repository-scoped plugin discovery

- [x] Add a Codex repo marketplace entry pinned to the exact Superpowers 7.0.2 commit.
- [x] Keep installation opt-in with AVAILABLE/ON_INSTALL policy.
- [x] Add a standard-library validator for marketplace, upstream plugin manifest, license and required skill frontmatter.
- [x] Add unit tests for the pin, opt-in policy, version mismatch and missing skills.
- [x] Add CI verification that fetches the exact upstream commit and validates the package.
- [x] Document Codex CLI and desktop installation without automatic user-home mutation.
- [ ] Install the plugin in a clean Codex CLI profile and verify skill discovery.
- [ ] Install the plugin in a clean Codex App profile and verify skill discovery.
- [ ] Exercise brainstorming, TDD, systematic debugging, verification and parallel-development workflows in a real harness.
