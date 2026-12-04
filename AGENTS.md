# MCP Lab — Agent Instructions

## Source of truth

The authoritative sources are the selected MCP Lab Git revision, its OpenSpec specifications, tests, CI evidence and official upstream documentation.

The installed legacy Home Lab is **not** a source of truth, runtime dependency, project registry, qualification service or prerequisite. Do not query it to determine MCP Lab architecture, status, versions, project enrollment, installed tools or acceptance.

When the MCP Lab Developer profile is installed, use its pinned upstream components as the owners of their domains:

- Beads: tasks, dependencies, blockers, claims and task status.
- OpenSpec: significant requirements, changes, specifications and acceptance.
- Codebase Memory: repository structure, symbol relationships, impact and relevant tests for an exact Git revision.
- Superpowers: agent-side design, planning, TDD, debugging, review and verification skills.

Git is the authoritative source history. GitHub/CI provide collaboration, review and independent verification. MCP Lab owns integration, authorization and lifecycle only.

Do not create a parallel task database, specification engine, source index or agent methodology.

## Bootstrap mode

The Developer profile is a product feature that MCP Lab must install and manage itself from pinned upstream artifacts. Do not depend on globally installed host copies.

Until the Developer profile is operational:

1. Use the existing OpenSpec change/tasks for scoped bootstrap work.
2. Use Git history, direct source inspection, repository search and CI for code-impact checks.
3. Use available agent skills and explicit test-first engineering.
4. Do not fabricate Beads task receipts, Codebase Memory indexing receipts or Superpowers installation evidence.
5. Keep missing upstream end-to-end checks open; do not claim qualification.
6. Do not require external project registration or a legacy host control plane.
7. Continue independent implementation and verification work that does not require the missing upstream capability.

## Required workflow

1. Confirm the selected repository, branch, commit and worktree state.
2. For significant behavior or architecture changes, create or update an OpenSpec change before implementation.
3. Use Beads native task/dependency workflows when the MCP Lab Developer profile is available.
4. Query Codebase Memory against the exact selected revision when the MCP Lab Developer profile is available.
5. Use Superpowers' applicable skills when available. Write tests before production code and verify the failing test before implementing.
6. Work in a dedicated branch/worktree when parallel agents are involved.
7. Run relevant unit, integration, security and acceptance checks.
8. Record the commit and actual verification evidence.
9. Validate/archive OpenSpec and refresh Codebase Memory against the new clean commit when those native tools are available.
10. Complete Beads tasks only after required evidence exists.

If an upstream component is not yet installed in MCP Lab, report only the specific workflow gate that depends on it; do not block unrelated work or silently substitute a home-grown implementation.

## Safety

Never expose or commit secrets. Do not modify external production infrastructure, routers, host services or credentials without explicit authorization. Never use unrestricted shell or unrestricted Docker socket access through MCP Core. Never claim completion without fresh verification evidence.
