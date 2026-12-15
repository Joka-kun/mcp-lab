# CI/CD: Local, GitHub and Hybrid

MCP Lab can run its full check, build and qualification cycle without a GitHub
account. GitHub is an optional Git hosting, publication and CI provider, not a
core dependency. Three modes are supported; all of them execute the **same**
check procedures from one source, `scripts/ci/run-checks.sh`, so there is never
a second, duplicated CI implementation.

## Single source of checks

`scripts/ci/run-checks.sh` is the only definition of the check procedures. It is
self-sufficient: it resolves the per-install pinned runtime, bootstraps the
Developer Ecosystem when needed, resolves the checksum-verified component
binaries and exports the environment the smoke procedures expect. It runs:

- component pin validation, unit + MCP integration tests, `compileall`;
- the JSON component manifest and the dependency lock (`uv lock --check`);
- Compose configuration and the Compose update lifecycle;
- a Docker image build for the exact checkout SHA;
- the canonical MCP STDIO catalog smoke and workspace gates;
- OpenSpec validation (`--all` and `--archived`) and the bounded OpenSpec
  lifecycle smoke;
- the Beads task/dependency/backup/restore lifecycle and the repository-managed
  Beads bootstrap smoke;
- the Codebase Memory index and scout smoke;
- whitespace checks and Gitleaks (skipped when Gitleaks is not installed).

Every run writes a qualification receipt binding the result to the exact Git
SHA, tree, state directory, runtime and per-check outcome
(`MCP_LAB_CI_RECEIPT`, default `<state>/ci-receipt.json`).

## Local mode

Run the whole cycle on local infrastructure:

```bash
./mcp-lab --version                 # materialise the pinned runtime once
scripts/ci/local-cicd.sh all        # checks + image build + SHA-bound receipt
scripts/ci/local-cicd.sh deploy     # confirmed Compose update for HEAD
```

`scripts/ci/local-cicd.sh` composes the existing tools — `run-checks.sh`,
`docker compose build`, `scripts/compose-update.sh` (snapshot + update +
rollback) and `mcp-lab backup` — and adds no new platform, container, database
or orchestrator. Local mode covers tests, integration checks, OpenSpec
validation, Gitleaks, dependency checks, Docker image build, qualification of
the exact Git tree, version management, release-artifact publication,
deployment, and backup/rollback.

Independent review, version management and release-artifact publication run
through the MCP developer workflow (`dev_review`, the version bump,
`dev_publish_local` / `dev_publish_export`); the Broker and Workers execute the
task checks in a disposable checkout, exactly as for any other project.

## GitHub mode

`.github/workflows/ci.yml` checks out the repository, installs the pinned
runtime, verifies the self-contained wheel, then calls
`bash scripts/ci/run-checks.sh` — the identical procedures Local mode runs —
and uploads the qualification receipt. It finishes with the performance
benchmark. GitHub runs the same checks; it does not define a separate set.

## Hybrid mode

Run Local mode for fast iteration and let GitHub Actions run the same
`run-checks.sh` procedures on push/pull request. Both modes report against the
same SHA and produce the same receipt shape, so results are comparable.

## Rules

- Do not substitute local results for required GitHub checks, and do not bypass
  branch protection. For GitHub-bound repositories the publication mode honours
  the active branch-protection rules.
- Do not require GitHub Actions to pass when a fully local mode is selected and
  the repository does not require those checks.
- Local qualification results are reproducible and bound to the exact Git SHA,
  check configuration and environment through the qualification receipt.