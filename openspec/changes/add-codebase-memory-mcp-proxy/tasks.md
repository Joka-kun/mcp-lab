## 1. Freshness-gated Core graph proxy

- [x] Refactor index status to return a verified workspace/binary context without duplicate executable hashing.
- [x] Add fixed native search_graph and trace_path operations restricted to the scout profile.
- [x] Enforce workspace registry and exact-revision receipt checks before every graph query.
- [x] Add bounded query/name/direction/depth/limit validation.
- [x] Add two lazy MCP Core tool handlers and server contract tests.
- [ ] Extend CI to verify real Core graph search/trace and stale-worktree rejection over STDIO.
- [ ] Record passing CI evidence and update Codebase Memory qualification/roadmap.
