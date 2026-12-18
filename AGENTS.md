# Working agreement for coding agents

## Discover the project

Read the nearest applicable instructions, README, contribution guide and
current plan. Identify the repository root, remote, active branch, requested
revision and uncommitted changes. Find build and test commands in the
project's manifests and CI configuration. Use the project's own toolchain,
lockfiles and task tracker. Never assume a particular language, provider,
machine path or hosting service.

## Coordinate changes

- Reuse the matching issue, change and branch. Record the base commit and
  acceptance checks. Respect active ownership and existing edits.
- Give independent workers separate checkouts at the same base. Attach
  each result to its task, source revision, tested tree and review.
- Combine compatible results from one project into a single proposed update.
  Exclude stale, incomplete and published work. Preserve every source result
  when a conflict requires resolution.
- Test and review the combined tree. Approval of a part cannot authorize a
  different tree. Record the final revision and contributing tasks.

## Work safely

Use the narrowest authorized interface. Keep credentials, private state and
machine settings outside source control. Use disposable test data. Avoid
running untrusted project code on a privileged host. Do not silently relax
permissions, disable checks or replace existing work.

## Verify and deliver

Add a regression test for behavior changes. Run targeted checks, then the
applicable project suite. Inspect the final diff and document changes to
installation, configuration and recovery. Report failures and skipped tests.

Show the proposed publication and obtain explicit confirmation before
publishing. Treat merge and production rollout as separate decisions.
Preserve rollback data and report only stages verified on the exact revision.

## Repository instructions

For this checkout, also follow the [MCP Lab engineering guide](docs/mcp-lab-engineering.md).
For a different project, start from the [portable template](docs/templates/AGENTS.md)
and preserve any local instructions that already exist.
