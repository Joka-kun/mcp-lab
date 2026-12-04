# MCP Lab — Agent Instructions

## Source of truth

When the Developer profile is installed, use the four mandatory upstream components as the only owners of their respective domains:

- Beads: tasks, dependencies, blockers, claims and task status. Start with bd prime; use bd ready/show/create/update/dep/close as appropriate.
- OpenSpec: significant requirements and changes. Use native OpenSpec skills and CLI validation.
- Codebase Memory: repository structure, symbol relationships, impact and relevant tests. Query the actual selected Git revision before making changes.
- Superpowers: use the upstream skills for brainstorming/design, planning, TDD, debugging, review and verification.

Git is the authoritative source history. GitHub/CI provide independent review and verification. MCP Lab owns integration, authorization and lifecycle only.

Do not create Markdown TODOs, a second task database, a parallel spec system, a custom source index or another agent methodology as a substitute for these tools.

## Required workflow

1. Read the current Beads task and dependencies.
2. For significant changes, create or update an OpenSpec change before implementation.
3. Confirm the selected repository and clean Git revision.
4. Query Codebase Memory for architecture, relevant symbols, dependencies and tests.
5. Use Superpowers' applicable skills. Write tests before production code and verify the failing test before implementing.
6. Work in a dedicated branch/worktree when parallel agents are involved.
7. Run relevant unit, integration, security and acceptance checks.
8. Record the commit and actual verification evidence.
9. Validate/archive OpenSpec and refresh Codebase Memory against the new clean commit.
10. Complete Beads only after the required evidence exists.

If a required upstream component is not installed or available, report the missing component and stop the workflow that depends on it. Do not silently substitute a home-grown system.

## Safety

Never expose or commit secrets. Do not modify production infrastructure, routers, host services or credentials without explicit authorization. Never use unrestricted shell or unrestricted Docker socket access through MCP Core. Never claim completion without fresh verification evidence.
