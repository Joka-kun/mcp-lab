# CI/CD: Local, GitHub and Hybrid

MCP Lab can run its full check, build and qualification cycle without a GitHub
account. GitHub is an optional Git hosting, publication and CI provider, not a
core dependency. Three modes are supported; all of them execute the **same**
check procedures from one source, `scripts/ci/run-checks.sh`, so there is never
a second, duplicated CI implementation.

## Single source of checks

`scripts/ci/run-checks.sh` is the only definition of the check procedures. It is
self-sufficient: it builds/selects the exact release executable via Cargo's
artifact output (not a per-install binary), bootstraps the
Developer Ecosystem when needed, resolves the checksum-verified component
binaries and exports the environment the smoke procedures expect. It runs:

- the JSON component manifest (`jq empty`), Compose configuration and the
  Compose update / upgrade lifecycle (`bash -n`);
- selection of the Cargo release artifact, including rejection of stale caches,
  failed builds and ambiguous artifact output;
- Rust format, Clippy and unit-test parity for the Core (`cargo fmt --check`,
  `cargo clippy -D warnings`, `cargo test --locked`);
- a Docker image build and stamp check for the exact checkout SHA;
- whitespace checks and the Rust CLI probes (`status`, `doctor`,
  `workspace list`, `components list`);
- OpenSpec validation (`--all` and `--archived`);
- the Beads task/dependency/backup/restore lifecycle and the repository-managed
  Beads bootstrap smoke;
- Gitleaks (skipped when Gitleaks is not installed).

Every run writes a qualification receipt binding the result to the exact Git
SHA, tree, state directory, runtime and per-check outcome
(`MCP_LAB_CI_RECEIPT`, default `<state>/ci-receipt.json`). Each check's full
output is also kept under `<state>/logs/<check>.log`; a failing check prints the
tail of its own log, so a one-off failure stays attributable after the run.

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

`all` and `qualify` require a clean checkout and check it again before
finishing. Both honour `MCP_LAB_CI_RECEIPT` (default
`.state/ci-receipt-<sha>.json`); use an ignored path or one outside the checkout.
`all` rejects explicit skips. It builds the Compose `mcp` service once under a
unique CI tag, verifies the embedded SHA offline, and passes the immutable
image ID to the Docker qualification tests in the single unit-suite run.
Only after the checks pass is that ID tagged as the configured Compose image.
The receipt includes the ID and the build, stamp and tag outcomes. No service is
started or updated. Compose overrides must honour `MCP_LAB_IMAGE` and must not
add build tags. Other check modes still use the standard Docker build.

Independent review, version management and release-artifact publication run
through the MCP developer workflow (`dev_review`, the version bump,
`dev_publish_local` / `dev_publish_export`); the Broker and Workers execute the
task checks in a disposable checkout, exactly as for any other project.

## Fast iteration on a local host

Qualification is fastest where the checkout lives on local disk and the pinned
runtime and Developer Ecosystem components are already materialised — typically
the deployment host. Always run the checks in a **disposable checkout**, never in
the deployed one, so an interrupted run cannot touch live state or the release tree:

```bash
git clone --branch <branch> <repository> <ci-checkout>
cd <ci-checkout> && ./mcp-lab --version
scripts/ci/local-cicd.sh checks        # the full procedure set
scripts/ci/local-cicd.sh checks-fast   # same procedures, image build and scan skipped
```

Each check reports its own duration, and the receipt records `durations_seconds`
per check plus `total_seconds`, so the slowest check is always visible. A checkout
that already carries a deployment can be qualified against an isolated registry:

```bash
MCP_LAB_STATE_DIR=<isolated-state-dir> scripts/ci/local-cicd.sh checks-fast
```

A run pointed outside the deployment root behaves as a local run: it never inherits
the deployed stack's state root, ownership decision, or Compose delegation. GitHub
Actions stays the release gate for GitHub-bound workspaces.

## GitHub mode

`.github/workflows/ci.yml` checks out the repository, installs the qualified
Rust toolchain, fetches the locked Core dependencies, verifies the built CLI,
then calls `bash scripts/ci/run-checks.sh` — the identical procedures Local
mode runs — and uploads the qualification receipt. GitHub runs the same
checks; it does not define a separate set.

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
