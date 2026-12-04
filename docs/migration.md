> **Legacy-only reference.** This document describes the superseded Home Lab runtime import and source-admission pipeline. It is retained for historical evidence and must not be treated as a Greenfield MCP Lab requirement or release gate. See [the target architecture](architecture.md), [ADR 0008](adr/0008-greenfield-platform-architecture.md) and the [active roadmap](roadmap.md). Do not resume the 55/56 source-parity recovery or 41/42-tool candidate pipeline unless a specific required capability is shown to depend on it.

**Maintainer-only:** this procedure is for importing an existing runtime snapshot into the repository. End users and friends do not run it; they use the guided install flow.

# Runtime migration

## Status: read-only preflight and inactive staging implemented; apply remains blocked

## Source admission gate (before selecting a snapshot)

Treat source admission as immutable evidence collection, not as a file-copy operation.

1. Record the owner-approved source root and scope, expected Git commit (or explicit no-Git state), branch, and tracked/staged/modified/untracked status. Identify nested repositories and submodules before selecting files.
2. Inventory exact relative paths, file types/modes, sizes and SHA-256 values. Inspect symlinks and ancestor symlinks explicitly; never follow them during admission. The current selector enforces a 2 MiB maximum per source file and a fixed 56-file imported Python inventory.
3. Review source ownership/licensing, dependencies, existing test commands, secret-scan results and ignored/excluded files. Bind the immutable snapshot and every test receipt to the exact source commit/snapshot and test-recipe digest.
4. Any unknown source root, unexplained dirty state, missing ownership/license evidence, unexpected path, symlink, nested repository or digest mismatch is a HOLD—not permission to infer or repair the source.

Non-destructive rules: never use broad staging (`git add .` or `git add -A`), reset, clean, force-checkout, force-push or rewrite existing history. Never commit pre-existing dirty changes. Never copy `.git` metadata or silently include submodules. Stage only explicitly reviewed paths and verify the resulting tree digest. Exclude credentials, private keys, environment files, certificates, user/customer data, databases, caches, logs, backups, model weights, generated artifacts and build outputs.

Candidate runtime qualification runs network-disabled after build-time dependency installation and without host-home, Docker-socket or secret-store mounts. Use pinned test images, bounded test inputs and negative controls for path traversal, symlinks, permission escalation and stale-source behavior. Repository admission never authorizes production cutover; that requires a separately approved target, backup, health criteria and rollback plan.

### Admission limits and state preservation

- General source admission defaults to at most 10,000 files and 2 MiB per file. This migration selector is intentionally stricter: it admits one fixed 56-file Python inventory, with the same 2 MiB per-file ceiling.
- Reject unreviewed nested or ancestor Git repositories and unapproved submodules. Use an isolated clone or native Git worktree for candidate edits; never mutate the original source checkout as part of admission.
- Preserve the original source tree and its working state until the imported module has passed its intended acceptance tests.
- If a candidate refresh fails, do not replace an accepted index or receipt. Retain the last accepted version and mark the new candidate stale.
- A production cutover requires a separate plan naming the exact target, backup, runtime identity, health checks, owner approval, rollback trigger and post-cutover verification.

### Source-to-module integration sequence

1. Complete read-only inventory and source identity verification.
2. Create an immutable snapshot of only the reviewed paths.
3. Review secrets, licensing, ownership, dependencies and existing tests.
4. Map the source's public behavior to a documented MCP Lab module contract.
5. Extract the smallest useful vertical slice into an isolated branch/worktree.
6. Add tests and compatibility adapters; do not copy unrelated files.
7. Run module, contract, integration and security tests in the pinned isolated environment.
8. Review the exact diff, provenance and test receipts.
9. Merge only after acceptance, retaining rollback references.
10. Leave the original source unchanged until the new module is proven in its intended environment.

The old host-oriented apply/install/publish path has been removed. The migration tool provides read-only qualification and a separate copy-only staging job inside the pinned Docker image. Neither installs dependencies, modifies the active runtime, creates a virtual environment or publishes Git commits. Staging implementation has not yet been qualified against the live source.

Run the image build and preflight explicitly:

~~~sh
./bin/mcp-lab install --maintenance
./bin/mcp-lab migrate-runtime --check --source-root /absolute/path/to/selected/source --deployed-root /absolute/path/to/deployed/runtime
# Optional inactive candidate, after reviewing the preflight:
./bin/mcp-lab migrate-runtime --stage --source-root /absolute/path/to/selected/source --deployed-root /absolute/path/to/deployed/runtime
~~~

The source and deployed runtime paths must be absolute and exist. Omission of the mode defaults to read-only `--check`. Conflicting or repeated modes, repeated source options and unknown arguments are rejected before dispatching a migration container. Both modes require the explicit maintainer image built with `./bin/mcp-lab install --maintenance` and do not rebuild it. The default runtime image intentionally excludes migration and Gitleaks tooling. The launcher requires absolute existing directories, rejects `.`/`..` and every symlinked path component for both roots, and preserves the original paths instead of canonicalizing them with `pwd -P`; Compose mounts them at `/source` and `/deployed` read-only. The migrator independently reopens each path component with `O_DIRECTORY|O_NOFOLLOW`, so path validation remains fail-closed inside the container. The Python collector rejects relative source roots instead of resolving them against its current working directory. Both jobs have no network. The pinned legacy selector is inspected as data, never executed. The CLI prints `READ-ONLY CHECK PASS` only for `--check` and `CANDIDATE STAGE PASS` only after successful `--stage`; staged candidates remain inactive and unaccepted. The migrator service has a read-only root filesystem, no project writable mounts, no secret mount and only a temporary `/tmp` tmpfs.

## What the current check verifies

1. Pinned selector, canonical server and deployed source-freeze hashes; the product 29-pin input must exactly match the source freeze after removing installer-only `pip==24.0`, and the committed universal hash lock must match its reviewed SHA-256 with hashes for every package; exact selected runtime/candidate module set and exclusions.
2. Exact selected/deployed Python file sets, individual byte hashes, deployment manifest and recorded version stamp (not a fresh live interpreter probe).
3. Python 3.12 toolchain availability inside the image.
4. Parse each selected Python module once from its captured source bytes, compile the AST without executing it, and reuse that AST map to validate the 38 literal `REGISTRATIONS` entries against local module files and top-level definitions. The validator performs no file reads or imports.
5. Gitleaks scans a temporary snapshot for read-only `--check`. For `--stage`, it scans the final inactive candidate after exact-byte write/readback; a failed scan removes only that attempt's candidate. Staging no longer writes and scans a duplicate temporary snapshot.

A successful check means only that the selected source snapshot is internally consistent and passes these preflight checks. It does not mean the runtime has been imported or that the MCP protocol is accepted.

**Current HOLD:** all 56 deployed files match their manifest; the prior selected-source audit matches 55/56, with only the Compose adapter differing. See [runtime baseline](architecture/current-runtime-baseline.md) for evidence and the recovery/qualification decision. Do not stage a mismatched snapshot, relax the gate, or replace production files to make the check pass.

## Exact selection

- runtime/: 51 top-level Python files.
- Excluded: one temporary module explicitly excluded by the source selector.
- Included runtime modules: 50.
- Active candidate list: seven names from the deployment selector.
- one duplicate candidate module exists in both source roots with different bytes. The selector pins the two SHA-256 prefixes and explicitly chooses the runtime copy.
- Six candidate-only modules are added.
- Expected imported Python file count: 56.

The migration script refuses to proceed if the selector, server, source-freeze or product hash-lock identity changes, if the source/deployment parity check fails, if a selected file is missing, if an unexpected collision appears, or if the selected file count changes.

## Pinned source identities

| Input | SHA-256 |
|---|---|
| Deployment selector | b69e869481ae2dec583b14d26e0b2e206e98af4ce1e935195e93b3b73e960910 |
| runtime/server.py | bb5feeb374090cc8c487b6b0eef4bb4cf46748d010b9a7c8a361b8fc32845286 |
| Deployed source freeze (30 exact pins, including installer-only `pip==24.0`) | `5ec9bc6a72d8aac3d8d6a72071bfade9f84dff49f07d17ebaa9a9982bf54fd11` |
| Product universal hash lock (30 resolved packages; `pywin32` is Windows-only) | `6d560355f7599322d8417e713e334ee261af33bef86a13191f49c2ab47610cfa` |
| Runtime side of scoped-router collision | 1cf70937d65e |
| Candidate side of scoped-router collision | 58eee02245e6 |

`lock-input/requirements.in` contains the 29 application pins and must exactly match the deployed source freeze after excluding installer-only `pip==24.0`. `runtime/requirements.lock` is the committed 30-package universal pip-compatible SHA-256 lock generated by checksum-pinned uv 0.13.13 (build-only); it contains no installer `pip` package and includes the Windows-only `pywin32` marker. CI regenerates the file and compares it byte-for-byte, then verifies `pip download --require-hashes --only-binary=:all:` for Linux amd64 and arm64 (29 applicable wheels on each architecture). The migration image includes the input and lock under `/workspace/lock-input`, outside `/workspace/runtime`. It verifies source-freeze/input parity and the product-lock digest, then stages only the product lock as `requirements.lock`; the candidate runtime inventory contains selector-approved Python modules, `requirements.lock` and `SOURCE-MANIFEST.json`, never `requirements.in` or the compiler-input directory. The unhashed source freeze is not copied into the candidate. The runtime image defers `pip install --require-hashes` until `runtime/server.py` is admitted, so the current placeholder runtime does not install unused application dependencies.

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
- Each attempt creates a unique candidate directory. The writer opens that directory once with `O_DIRECTORY|O_NOFOLLOW`, creates each basename relative to the pinned descriptor with `O_CREAT|O_EXCL|O_NOFOLLOW`, writes the exact payload bytes, fsyncs each file, reads it back once through the same descriptor, writes the manifest last and fsyncs the directory. `--stage` scans this final candidate with Gitleaks only after the write/readback check; a failed scan removes only this attempt's candidate. It does not create a second temporary copy. Read-only `--check` continues to use a temporary snapshot and removes it automatically. The displayed manifest digest is computed from the already verified in-memory manifest bytes, avoiding a redundant read. The migration checks the running Python 3.12 interpreter, not an external uv executable. An interruption may leave an incomplete candidate that must never be accepted.
- Copy the selector-approved runtime modules and committed product hash lock; keep the source freeze as an independently pinned parity input and record both digests in `SOURCE-MANIFEST.json`.
- Generate `SOURCE-MANIFEST.json` from the exact copied bytes.
- Preserve pre-existing project files and record the precise set created by this staging attempt.

### Phase B — isolated candidate build and offline discovery (implemented; qualification pending)

First validate every candidate file and manifest digest, and build a separate candidate image from the reviewed snapshot. Never build over or switch the active image before acceptance.

Candidate qualification opens the candidate root through pinned parent/root directory descriptors, rejects symlinked path components and rechecks the directory fingerprint. It reads the manifest and each payload file once through the pinned descriptor, verifies the recorded digest, compiles the exact captured Python bytes once, and passes the resulting AST map to a pure registrar validator. Registrar validation performs no filesystem reads and never imports candidate source modules.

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

2026-12-04: read-only actual source hash audit of all 56 selected modules (50 runtime + six candidate-only) against the unchanged deployed manifest SHA-256 6cd383f0ad6b8205ce18d10ff7f6c989c3d55df8c684248e9be1a6797672517e: 55/56 match; only homelab_compose.py differs. Desktop source 434 lines, SHA-256 28a6b9ca9b7767a710fd59eabdf71ff788d8e536e171c6367ff15faa42f234df; deployed 149 lines, SHA-256 62daa7828187e905fecae0c01a052f3522fb3cd671e61a1a7b938f2ad97999aa, matches manifest. Read both versions; source adds directory-FD/no-follow reads, exact-byte Compose input snapshots, path/fingerprint checks, and retains four named public handlers. This is source/deployment divergence, not dead code. HOLD admission: choose reviewed baseline with explicit source history and tests; never silently repin or deploy, and do not delete the security checks. All 56 deployed Python files have since been independently hashed against the deployed manifest (56/56; exact basename set, no missing/extra files). Full selected-source/deployed parity remains HOLD on the Compose adapter. Gitleaks on the exact staged candidate and independent MCP discovery remain pending.

The offline parity gate reports all detected differences between the three inputs (selected source, deployment manifest and deployed files) in one failed check. It distinguishes source-only divergence, deployed-only divergence, stale manifest and three different hashes. Missing/extra names are reported; extra unadmitted files are never opened. Invalid manifest structure or unsafe expected files still fail closed immediately. Source, candidate and deployed directory walks now use pinned directory descriptors with `O_DIRECTORY|O_NOFOLLOW`; expected files use `O_NOFOLLOW`, `fstat` fingerprints and a no-follow path recheck. Runtime/candidate inventories are revalidated against their pinned directory fingerprints, so concurrent entry replacement/addition fails closed. Candidate qualification hashes and compiles the same captured bytes, then passes the resulting AST map to registrar validation; it does not reread or reparse the 38 registrar modules. No mismatch category authorizes copying a differing module or changes the existing acceptance criteria. For the currently recorded `homelab_compose.py` divergence, preserve the stronger source-side checks and independently review history and tests before choosing a baseline; do not modify the live deployment simply to make the comparison pass.

Source selection reuses already-read runtime bytes for a collision and rejects inventory changes instead of replacing that snapshot with a second read. Candidate qualification reuses the syntax-checked AST map during registrar validation, avoiding a second parse of the 38 registrar modules. The strict three-way parity diagnostic and gate are unchanged: the known `homelab_compose.py` divergence remains a HOLD until explicitly resolved and qualified.

### Review of the Compose source transition (2026-12-04)

Read-only Home Lab engineering receipts establish the complete SHA-256 chain for the divergent module:

| State | SHA-256 | Evidence |
|---|---|---|
| Deployed baseline | `62daa7828187e905fecae0c01a052f3522fb3cd671e61a1a7b938f2ad97999aa` | deployment manifest and actual deployed bytes; before-hash of task hl7565c2b-tfu |
| Path containment update | `5b48adb9fd006ac5f3fa9d7f1ee3c75b21bed4bbb813a5236c8e8624b81a04ca` | accepted task hl7565c2b-tfu, source commit a96bcc064f03c606c3d3ec1ecd2de6569e89d29f |
| Transactional deployment update | `28a6b9ca9b7767a710fd59eabdf71ff788d8e536e171c6367ff15faa42f234df` | accepted task hl7565c2b-018, source commit 1542f75f802a88d3bfcbe46461569c5d9b55d671; matches observed current source |

Both tasks have historical passed test, source-commit, index and engineering-acceptance receipts. The latter also records the exact selector change from the original pin to the current pin. These are source acceptance receipts, not proof of deployment or independent MCP Lab qualification. Current regression test source has 532 lines, SHA-256 `b0ae18ce559eebb8ef2f0f53d862d7c4b2957c5f218243b2a158a652986143d2`, and 30 observed test methods covering path/symlink/input races, pinned override, scoped service and confirmation, schema preservation and rollback. The tests were read, not rerun in this iteration. Read-only Home Lab Git status/audit confirms source-root HEAD `1542f75f802a88d3bfcbe46461569c5d9b55d671` on `main`; tracked changes are limited to `ROADMAP.md` and `WORK_LOG.md`, with five untracked entries. The source-file history lists `1542f75`, `a96bcc0`, `bc366c6` and `7c3b510`. The pre-update blob at `62daa7828187e905fecae0c01a052f3522fb3cd671e61a1a7b938f2ad97999aa` has not yet been retrieved from Git and independently hashed. Do not stage from this dirty worktree or infer historical blob identity from receipts alone.

**Decision:** maintain two distinct snapshots. First qualify the deployed compatibility baseline; then carry the already accepted hardening into a separate candidate change. Do not copy the newer module over the live deployed file, change the existing deployment manifest, weaken the strict three-way equality gate or remove the stronger checks to save lines.

For the first snapshot, reconstruct an inactive reference source directory from the accepted source commit and the historical Git blob whose SHA-256 independently matches the old before-hash above. Keep the current reviewed selector and lock only if their bytes match the existing pins. Use `git log --format=%H -- source/runtime/homelab_compose.py` and `git show COMMIT:source/runtime/homelab_compose.py` on an authorized source checkout to locate and verify the historical blob. Export only the reviewed input files to a private, inactive project-local staging directory, preserving the original source tree and both versions. Verify all 56 source/deployed/manifest hashes using the existing preflight; never generate a reference blob by reading the deployed module alone. If the matching historical blob cannot be independently recovered, stop with HOLD. Capture the full MCP catalogue independently from the existing runtime, then qualify the candidate with the existing pipeline. This procedure requires an operator-accessible checkout and both read-only roots on the same Docker host; no arbitrary remote shell is available through the current connector.

For the second snapshot, preserve the stronger path/authorization rules and qualify the updated Compose adapter against the reference catalogue and negative tests in isolation. Keep native Docker Compose as the implementation of Compose semantics. Only consolidate duplicate input handling after proving equivalent behavior and checking secondary Compose inputs. No production service restart is required for either qualification.


### Historical source inventory is not an admission baseline (2026-12-04)

The Home Lab source mirror's `source/README.md` explicitly describes `SOURCE_MANIFEST.json` and `RUNTIME_INVENTORY_20261130.json` as historical capture inventories, not current source authority. The old `SOURCE_MANIFEST.json` entry for `runtime/homelab_compose.py` records `cc70fb5051058f3b7cff4959df9dedfbf1b632ebe7039741f647b9b64ac57288` (4,843 bytes); it is neither the current source nor the deployed file. The current reviewed source mirror is `28a6b9ca9b7767a710fd59eabdf71ff788d8e536e171c6367ff15faa42f234df` (17,028 bytes), and the actual deployed file is `62daa7828187e905fecae0c01a052f3522fb3cd671e61a1a7b938f2ad97999aa` (7,294 bytes). Do not use the historical `cc70fb` entry as a fourth candidate baseline or overwrite either current copy to make a manifest pass.

The recorded origin `/home/core/homelab-mcp` is explicitly reported as not being a Git repository; the desktop `Home_Lab` mirror is a separate Git checkout with current source commit `1542f75f802a88d3bfcbe46461569c5d9b55d671` and a dirty documentation/candidate worktree. Its accepted task receipts qualify the hardened source change, but they do not prove deployed equivalence. Continue to require independent retrieval of the historical deployed Git blob and SHA-256 equality to `62daa...`; if the blob cannot be recovered, remain HOLD. Do not stage from the dirty mirror or follow the symlinked origin path through an unapproved read route.

### Deterministic recovery of the historical Compose blob

Run this from a complete, authorized Home Lab source Git checkout (not the deployed runtime directory). It checks both possible repository-relative paths and every reachable commit, hashes the bytes returned by Git, and writes a temporary file only after an exact match. It does not stage, commit, rewrite history or modify the source tree.

```sh
python3 - <<'PY'
import hashlib, subprocess, sys, tempfile
from pathlib import Path

expected = "62daa7828187e905fecae0c01a052f3522fb3cd671e61a1a7b938f2ad97999aa"
paths = ("runtime/homelab_compose.py", "source/runtime/homelab_compose.py")
matches = []
for path in paths:
    try:
        commits = subprocess.check_output(
            ["git", "log", "--all", "--format=%H", "--", path],
            text=True, stderr=subprocess.DEVNULL,
        ).splitlines()
    except subprocess.CalledProcessError:
        continue
    for commit in commits:
        try:
            data = subprocess.check_output(
                ["git", "show", f"{commit}:{path}"], stderr=subprocess.DEVNULL
            )
        except subprocess.CalledProcessError:
            continue
        if hashlib.sha256(data).hexdigest() == expected:
            matches.append((commit, path, data))
if not matches:
    print("HOLD: no reachable historical blob matches the deployed baseline", file=sys.stderr)
    raise SystemExit(1)

# Multiple commits may contain the same exact blob; all matches are hashed.
commit, path, data = matches[0]
with tempfile.NamedTemporaryFile(
    prefix="mcp-lab-homelab_compose-baseline-", suffix=".py", delete=False
) as handle:
    handle.write(data)
    out = Path(handle.name)
print(f"MATCHES={len(matches)}")
print(f"COMMIT={commit}")
print(f"PATH={path}")
print(f"SHA256={hashlib.sha256(data).hexdigest()}")
print(f"OUTPUT={out}")
PY
```

If the script prints `HOLD`, stop: the checkout is shallow, incomplete or does not contain the deployed baseline. Do not fall back to copying the deployed file. If it prints `MATCH`, attach the temporary output file for independent re-hashing and review before any inactive reference snapshot is built. The snippet was syntax/behavior-tested against a synthetic Git repository; it has not yet been run against the Home Lab repository.
