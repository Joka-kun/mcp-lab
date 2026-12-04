**Maintainer-only:** this procedure is for importing an existing runtime snapshot into the repository. End users and friends do not run it; they use the guided install flow.

# Runtime migration

## Status: read-only preflight and inactive staging implemented; apply remains blocked

The old host-oriented apply/install/publish path has been removed. The migration tool provides read-only qualification and a separate copy-only staging job inside the pinned Docker image. Neither installs dependencies, modifies the active runtime, creates a virtual environment or publishes Git commits. Staging implementation has not yet been qualified against the live source.

Run the image build and preflight explicitly:

~~~sh
./bin/mcp-lab install
./bin/mcp-lab migrate-runtime --check --source-root /absolute/path/to/selected/source --deployed-root /absolute/path/to/deployed/runtime
# Optional inactive candidate, after reviewing the preflight:
./bin/mcp-lab migrate-runtime --stage --source-root /absolute/path/to/selected/source --deployed-root /absolute/path/to/deployed/runtime
~~~

The source and deployed runtime paths must be absolute and exist. Omission of the mode defaults to read-only `--check`. Conflicting or repeated modes, repeated source options and unknown arguments are rejected before dispatching a migration container. Both modes require an existing project image and do not rebuild it. The launcher resolves both paths and Compose mounts them at `/source` and `/deployed` read-only. Both jobs have no network. The pinned legacy selector is inspected as data, never executed. The migrator service has a read-only root filesystem, no project writable mounts, no secret mount and only a temporary `/tmp` tmpfs.

## What the current check verifies

1. Pinned selector, exact selected/deployed Python file sets, individual byte hashes, deployment manifest and recorded version stamp (not a fresh live interpreter probe).
2. Pinned selector and source hashes.
3. The selected runtime/candidate module set and exclusion rules.
4. Python 3.12 toolchain availability inside the image.
5. Python syntax compilation and static validation of the 38 literal `REGISTRATIONS` entries against local module files and top-level definitions, without importing them, in a temporary directory.
6. Gitleaks scanning in the temporary directory.

A successful check means only that the selected source snapshot is internally consistent and passes these preflight checks. It does not mean the runtime has been imported or that the MCP protocol is accepted.

## Exact selection

- runtime/: 51 top-level Python files.
- Excluded: one temporary module explicitly excluded by the source selector.
- Included runtime modules: 50.
- Active candidate list: seven names from the deployment selector.
- one duplicate candidate module exists in both source roots with different bytes. The selector pins the two SHA-256 prefixes and explicitly chooses the runtime copy.
- Six candidate-only modules are added.
- Expected imported Python file count: 56.

The migration script refuses to proceed if the selector, server or dependency lock hash changes, if the source/deployment parity check fails, if a selected file is missing, if an unexpected collision appears, or if the selected file count changes.

## Pinned source identities

| Input | SHA-256 |
|---|---|
| Deployment selector | b69e869481ae2dec583b14d26e0b2e206e98af4ce1e935195e93b3b73e960910 |
| runtime/server.py | bb5feeb374090cc8c487b6b0eef4bb4cf46748d010b9a7c8a361b8fc32845286 |
| Runtime requirements lock | 5ec9bc6a72d8aac3d8d6a72071bfade9f84dff49f07d17ebaa9a9982bf54fd11 |
| Runtime side of scoped-router collision | 1cf70937d65e |
| Candidate side of scoped-router collision | 58eee02245e6 |

The checkpoint above was re-reviewed on 2026-12-04 against all 366 lines of the selector and the source/deployed/manifest filename sets. The previous selector checkpoint was 2dfea78bdec5bad9b6fecefda655b13f340197c710f7ec8447c1dccf2a61408c; its exact historical bytes were not recovered. Source/server/lock and collision identity checks remain mandatory. The legacy selector is never executed; this is not a qualified release. A changed selector or source is a hard HOLD until independently reviewed; do not silently update a pin.

## Blocked operations

- `--apply`, `--install` and `--publish` are rejected.
- No host or project `.venv` is created.
- No active runtime files, source files, indexes or tool catalogues are written. Only explicit staging writes a candidate manifest under .migration/.
- No Git push is performed by a container.
- No tunnel profile, service, production process, router or firewall is changed.

## Required two-phase pipeline

The migration implementation is tracked separately in Beads as `hl7565c2b-eew`.

### Phase A — copy-only staging

- Run only after the read-only preflight passes.
- Use a dedicated stager Compose job; do not make the preflight container writable.
- Mount the admitted source and deployed runtime read-only.
- Mount only `.migration/` as the writable destination, not active `runtime/`; the stager has no network or secret mount.
- Each attempt creates a unique candidate directory. The same canonical manifest and payload bytes used for syntax and Gitleaks checks are written during staging; the manifest is written last and every file is read back. The migration checks the running Python 3.12 interpreter, not an external uv executable. Rejected attempts remove only their own new directory; an interruption may leave an incomplete candidate that must never be accepted.
- Copy the selector-approved runtime files and pinned dependency lock byte-for-byte.
- Generate `SOURCE-MANIFEST.json` from the exact copied bytes.
- Preserve pre-existing project files and record the precise set created by this staging attempt.

### Phase B — isolated candidate build and offline discovery (implemented; qualification pending)

First validate every candidate file and manifest digest, and build a separate candidate image from the reviewed snapshot. Never build over or switch the active image before acceptance.

~~~sh
./bin/mcp-lab candidate-build candidate-NAME MANIFEST_SHA256
./bin/mcp-lab candidate-verify MANIFEST_SHA256 < baseline.json
~~~

Use the exact candidate basename and digest printed by staging. The baseline must be a separately captured successful discovery report from the reviewed existing runtime including the full 41/42-tool catalogue and its digest (not generated from the candidate itself). Candidate build uses a named BuildKit context, checks exact file hashes again inside the image, scans source and installs hash-pinned dependencies. Offline verification runs the image ID with no network, host mounts or real credentials and emits the source digest, image ID and catalogue. Matching counts alone cannot pass. Catalogue format 2 uses the SDK's complete non-null wire descriptor (including output schemas, annotations and metadata), rather than a hand-selected three-field subset. Recapture older baselines using the same verifier version on the independently reviewed reference runtime; never derive the reference from the candidate. Treat catalogue metadata as potentially private and review it before publication. The verifier follows opaque pagination cursors within a total timeout and fails closed on loops or catalogue limits. If tools need environment configuration for discovery, the offline gate may HOLD; use reviewed synthetic configuration in a separate future test, never production secrets. This is not promotion, tool behavior verification or live cutover.

- Rebuild the pinned image; install dependencies only during the Docker image build from `runtime/requirements.lock`.
- Run syntax, dependency and Gitleaks checks in the image.
- Run read-only MCP initialize and tools/list with the exact source environment.
- Require the observed tool surface to match the accepted 41/42 profile; do not infer tool count from registrar count.
- Validate unique tool names and object input schemas.
- Generate deterministic `TOOL-CATALOGUE.json` and bind it to `SOURCE-MANIFEST.json` by SHA-256.
- Publish through a separate explicit GitHub commit/PR action after acceptance. The migrator container must not push Git.

If acceptance fails, roll back only files created by Phase A. Do not remove pre-existing files, source files, production state or any other project. Runtime cutover is a separate approved operation with an explicit rollback plan.

## Exclusions

The migration imports only selector-approved Python sources and the pinned dependency lock. Do not copy:

- `.git`, `.venv`, `__pycache__`, build output or caches;
- project indexes, registries, identities or workflow/task-tracking state;
- databases, logs, backups, customer/user data or model weights;
- `.env`, API keys, private keys, certificates or tunnel profiles;
- systemd units, sudoers files, root helpers, firewall rules or router configuration;
- historical installers, deployment output or generated `deployment_sha256.json`.

Project identities and indexes are registered or rebuilt separately after runtime migration. The original source tree is never modified, and migration never stages or publishes Git changes.

The canonical existing runtime source remains read-only throughout source admission. No production service or router change is part of migration.

## Export a reference catalogue

For an already installed, independently reviewed MCP Lab runtime, use `./bin/mcp-lab verify --expected-count 41 --include-catalogue > baseline.json` (42 for the enrolled profile). This command uses the installed image in the agent service without rebuilding or exposing the tunnel key. For migration from an existing external runtime, run the reviewed verifier with that runtime's own pinned SDK and command; do not generate the reference from the candidate. A catalogue is discovery evidence only, not a proof of tool behavior. Review it for private content before sharing or committing.

The candidate integrity check repeats the same static registrar validation. It is specific to the pinned legacy snapshot, not an extra executable registry or a constraint on future generic MCP servers. Static registration checks do not prove indirect dependency closure, callable behavior, or live compatibility. No module is removed solely because it is not directly registered.

Candidate admission also requires the recorded deployed-manifest SHA-256 and every selector-required candidate module. This is a receipt of the staged parity check, not independent authentication: retain the digest printed by the trusted staging operation. Both baseline and observed discovery reports must have a successful status, exact count, format and catalogue digest, with zero tool calls. The reference report is validated before starting the candidate process. JSON duplicate keys and nonstandard constants are rejected by the same reader for deployment, snapshot and baseline manifests.

### Current live-source blocker (2026-12-04)

2026-12-04: read-only actual source hash audit of all 56 selected modules (50 runtime + six candidate-only) against the unchanged deployed manifest SHA-256 6cd383f0ad6b8205ce18d10ff7f6c989c3d55df8c684248e9be1a6797672517e: 55/56 match; only homelab_compose.py differs. Desktop source 434 lines, SHA-256 28a6b9ca9b7767a710fd59eabdf71ff788d8e536e171c6367ff15faa42f234df; deployed 149 lines, SHA-256 62daa7828187e905fecae0c01a052f3522fb3cd671e61a1a7b938f2ad97999aa, matches manifest. Read both versions; source adds directory-FD/no-follow reads, exact-byte Compose input snapshots, path/fingerprint checks, and retains four named public handlers. This is source/deployment divergence, not dead code. HOLD admission: choose reviewed baseline with explicit source history and tests; never silently repin or deploy, and do not delete the security checks. Actual byte comparison of all deployed files, Gitleaks and discovery remain pending.

The offline parity gate reports all detected differences between the three inputs (selected source, deployment manifest and deployed files) in one failed check. It distinguishes source-only divergence, deployed-only divergence, stale manifest and three different hashes. Missing/extra names are reported; extra unadmitted files are never opened. Invalid manifest structure or unsafe expected files still fail closed immediately. No mismatch category authorizes copying a differing module or changes the existing acceptance criteria. For the currently recorded `homelab_compose.py` divergence, preserve the stronger source-side checks and independently review history and tests before choosing a baseline; do not modify the live deployment simply to make the comparison pass.

Source selection reuses already-read runtime bytes for a collision and rejects inventory changes instead of replacing that snapshot with a second read. The strict three-way parity diagnostic and gate are unchanged: the known `homelab_compose.py` divergence remains a HOLD until explicitly resolved and qualified.
