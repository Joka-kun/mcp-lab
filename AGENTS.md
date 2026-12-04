# MCP Lab Agent Workflow

This repository is a greenfield MCP Lab product. Do not treat the previous Home Lab migration scaffold, its registrar inventory or historical tool count as product requirements.

## Authoritative tools

- **Beads** owns engineering tasks, dependencies, blockers and completion. Run `bd prime`, inspect `bd ready`, and claim with `bd update <id> --claim`. Do not create parallel task databases.
- **OpenSpec** owns requirements, change proposals, specs, validation and archive.
- **Codebase Memory** owns structural repository intelligence. Verify its index receipt against the exact Git revision before relying on graph results.
- **Superpowers** supplies brainstorming, planning, TDD, systematic debugging, worktree isolation, review and verification skills.

The Beads store and Developer profile are being initialized. If native commands are not installed, do not invent a substitute tracker; record the blocker in OpenSpec and ROADMAP.

## Engineering rules

1. Inspect raw source, tests, locks and CI before changing architecture.
2. Update OpenSpec requirements and acceptance criteria before significant implementation.
3. Use a failing test before production code; make the smallest change that passes.
4. Use isolated Git worktrees for independent parallel changes.
5. Never expose unrestricted shell, root or raw Docker socket access through MCP Core.
6. Keep secrets out of Git, logs, command arguments and child-agent environments.
7. Bind test and CI evidence to the exact commit.
8. Re-index Codebase Memory after source changes and verify its revision receipt.
9. Do not close Beads tasks until tests, CI evidence, commit and OpenSpec archive are recorded.
10. Update root ROADMAP.md after every project-changing session. Never mark planned work complete.
