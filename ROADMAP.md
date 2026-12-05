# MCP Lab roadmap

MCP Lab is a standalone, local-first development system. OpenSpec owns requirements, Beads owns engineering tasks in the designated checkout, and SQLite owns execution state. New checkout-based runs use the ignored `.state/registry` directory. Existing XDG databases remain discoverable for compatibility. The [Beads seed](.beads/bootstrap.jsonl) supplies stable task IDs. The live task store records their current status.

## Working today

| Area | Available | Boundary |
| --- | --- | --- |
| Distribution | One Docker image carries MCP Lab, Beads, OpenSpec and Codebase Memory. The image was verified with fresh state and networking disabled. | A rebuild can reuse matching components from a trusted local image. The build prepares the three native tools in parallel. Missing pins require downloads. A prepared image runs offline. |
| Local projects | Explicit Local, GitHub and Hybrid attachments. Local verification uses a recorded Git base and retains the original checkout. | GitHub inspection and delivery use the operator host's authenticated GitHub CLI. |
| Queue and worker | SQLite records attempts, reviews and delivery evidence. One coordinator per state directory runs up to two isolated Docker executions, recovers interrupted work and supports cancelling waiting runs and retrying failed Docker runs. | The coordinator runs on one host. The default is one execution slot. |
| Beads intake | The CLI reads task details, queues a selected ready task or picks the highest-priority ready task. An idle worker can pull tasks and rechecks readiness before execution. Reviewed outcomes can be recorded with `workflow complete-task`, including recovery after an interrupted receipt. A task reopened after a recorded outcome stays open. | Recording the outcome is an explicit operator command. |
| Review and delivery | Separate review checks the verified tree. Confirmed publication can create a draft PR and inspect CI for its recorded commit. | Approved intents persist in SQLite. The operator can reconcile a pending PR with read-only GitHub calls. |
| Mini-PC | Olympus runs the verified image built from revision [b7d9de78](https://github.com/Joka-kun/mcp-lab/commit/b7d9de78). The persistent state is mounted from the deployment directory. The prior state archive and SHA-256 are in the Olympus backups directory. | Production readiness reports Core and SQLite ready, with no registered workspaces. Component checksums pass in the container. Developer tools remain candidates pending workflow qualification. |

GitHub Actions on [b7d9de78](https://github.com/Joka-kun/mcp-lab/commit/b7d9de78) reported failure without running steps because no runner was assigned. Local tests, pinned Gitleaks and the mini-PC acceptance suite ran separately. See [performance measurements](docs/performance.md).

## Qualification

| Area | Verified | Remaining |
| --- | --- | --- |
| Local and Hybrid (`mcplab-accept`) | The [acceptance fixture](scripts/ci/accept_workflow.sh) connects real Beads and OpenSpec to offline verification and exact-tree review. Authenticated GitHub reads passed. A small patch passed checks and separate exact-tree review in both Local and Hybrid using [Qwen2.5-Coder 3B Q4_K_M](https://huggingface.co/Qwen/Qwen2.5-Coder-3B-Instruct-GGUF/tree/f74adce6aa16316c625447af059dbebe4983757c) with llama.cpp build b13019 on the local CPU. The model was loaded only for the test. | Qualify arbitrary engineering tasks and a containerized inference setup. |
| Backup and recovery (`mcplab-recovery`) | [Managed snapshots](docs/recovery.md) restore SQLite, workflow artifacts and Beads in disposable directories. Process-death tests cover submission before and after queue commit, replacement input before attempt commit, and verification before completion commit. Backup maintenance removes abandoned submission staging and disposable review and delivery checkouts. Interrupted-review logs survive and the review can be retried. The mini-PC acceptance fixture checks corruption rejection, interrupted-run recovery and rollback. The [offline upgrade rehearsal](scripts/ci/accept_upgrade.sh) preserved a verified run and rolled back fixture state on the mini-PC. | Qualified. The live update to b7d9de78 passed offline rehearsal, readiness and bundled-component checksum checks. A checksum-verified pre-upgrade archive is retained on Olympus. |
| GitHub reconciliation (`mcplab-delivery`) | The API fixture covers SHA drift. In a private disposable GitHub repository, MCP Lab published a real draft, recovered it after an injected lost response, matched the exact head SHA and confirmed that retry left a single PR. The temporary repository was deleted and its endpoint returned 404. | Qualified. |
| Superpowers (`mcplab-skills`) | Codex 0.158.0 discovered four pinned 7.0.2 skills in a fresh trusted fixture, then read the pinned verification skill, ran the disposable check and returned its independently generated token in an authenticated read-only Codex session. | Run a representative engineering task that exercises the other skills. |
| BMad Loop (`mcplab-bmad`) | The [OpenSpec decision](openspec/changes/repository-developer-profile/design.md#bmad-loop-integration-decision) keeps one scheduler and one task ledger. | Compare the same task as an optional methodology pilot with a free runner for both sides. |
| Parallel work | Two independent fixture checks ran simultaneously under the same coordinator on the mini-PC. Repeated Beads intake returned the original run ID. The coordinator keeps at most two submitted jobs, reads ready runs in pages of 64 and refills a free slot while its peer runs. | Larger workloads and separate coordinator hosts require their own qualification. |
| Platform | Offline amd64 candidate, Codebase Memory Sigstore checksums for both architecture pins, and read-only `mcp-lab doctor`. Pinned Beads, OpenSpec, Codebase Memory and tunnel-client ARM64 binaries returned their expected versions under QEMU. The pinned tunnel-client 0.0.22 passed loopback and hosted restart tests. In the hosted test, two actual ChatGPT `lab_status` calls returned `core_status=ready`, `state_status=ready` and `version=0.1.0`, before and after systemd replaced the isolated 0.0.22 process on the mini-PC. The fixture used a fresh MCP registry and read-only stdio. The test plugin was uninstalled, the hosted tunnel deleted and the temporary service removed. | Native ARM64 execution requires an ARM64 host. The PC and mini-PC are x86-64. |

## Active engineering work

| OpenSpec change | Progress | Remaining evidence or implementation |
| --- | ---: | --- |
| `greenfield-platform` | 28/37 | Native ARM64 and signed-bundle qualification; full Developer Ecosystem workflow; managed component lifecycle and update/restore; read-only infrastructure; profiles; clean-room acceptance. |
| `share-bounded-process-runner` | 3/5 | The 214-test unit/MCP suite, strict OpenSpec validation and pinned Gitleaks scan passed locally on `main` at `84144272`. Still needs final rebased-head qualification, hosted CI and Secret Scan for that exact head. |
| `optimize-artifact-inventory-hot-path` | 12/12 | The 214-test unit/MCP suite passed offline on the mini-PC; strict OpenSpec validation passed for all active changes and main specs. |
| `add-openspec-cli-lifecycle` | 10/11 | The 214-test unit/MCP suite, strict OpenSpec validation and pinned Gitleaks scan passed locally on `main` at `84144272`. Still needs hosted CI and Secret Scan on the final rebased head. |

## Release gate

Release evidence includes the exact Git SHA, an offline image check with fresh state, the workflow and recovery results, and rollback instructions. Production upgrades, releases and repository merges require operator confirmation.
