# MCP Lab roadmap

MCP Lab is a standalone, local-first development system. OpenSpec owns requirements, Beads owns engineering tasks in the designated checkout, and SQLite owns execution state. The [Beads seed](.beads/bootstrap.jsonl) supplies stable task IDs. The live task store records their current status.

## Working today

| Area | Available | Boundary |
| --- | --- | --- |
| Distribution | One Docker image carries MCP Lab, Beads, OpenSpec and Codebase Memory. The image was verified with fresh state and networking disabled. | Building the image downloads pinned artifacts. A prepared image runs offline. |
| Local projects | Explicit Local, GitHub and Hybrid attachments. Local verification uses a recorded Git base and retains the original checkout. | GitHub inspection and delivery use the operator host's authenticated GitHub CLI. |
| Queue and worker | SQLite records attempts, reviews and delivery evidence. One queue worker per state directory runs isolated Docker steps, recovers interrupted work and supports cancelling waiting runs and retrying failed Docker runs. | Multi-worker coordination and cross-host leases remain open. |
| Beads intake | The CLI reads task details, queues a selected ready task or picks the highest-priority ready task. An idle worker can pull tasks and rechecks readiness before execution. | Updating Beads with verified outcomes remains open. |
| Review and delivery | Separate review checks the verified tree. Confirmed publication can create a draft PR and inspect CI for its recorded commit. | A durable remote-operation queue and explicit reconciliation are still needed. |
| Mini-PC | The release with bundled tools runs under Olympus at revision [4718e02e](https://github.com/Joka-kun/mcp-lab/commit/4718e02ea8f967aaade49dc5ecc29e793ff1753a7440db972d8b09404c8c5da1). The state directory is mounted from the deployment directory. | Production operation and new commits in main have separate verification evidence. |

The most recent checked GitHub-hosted [CI](https://github.com/Joka-kun/mcp-lab/actions/runs/47557173842) and [secret scan](https://github.com/Joka-kun/mcp-lab/actions/runs/47557173879) on `d8044c59` had no assigned runner and executed zero steps. Use local and mini-PC results as separate evidence until a hosted job executes. See [performance measurements](docs/performance.md).

## Remaining orchestrator work

| Priority | Deliverable | Acceptance |
| --- | --- | --- |
| Next | **Qualify one complete Local and Hybrid workflow** (`mcplab-accept`) | Register a disposable project from a fresh release. Use an actual Beads task, OpenSpec change and configured executor. Verify the patch, review the same Git tree, and confirm the source checkout is clean. For Hybrid, exercise read-only GitHub access and the approved draft PR path with a test fixture. |
| Next | **Backup and restore** (`mcplab-recovery`) | Take and restore a backup of Beads, SQLite and required artifacts in a fresh directory. Recover an interrupted run and demonstrate rollback without touching the live instance. |
| Next | **GitHub reconciliation** (`mcplab-delivery`) | Persist approved remote actions. Simulate a lost response after draft creation and verify that the retry finds the same PR and exact head. |
| After workflow qualification | **Superpowers** (`mcplab-skills`) | Confirm discovery and use of the pinned skills in a supported agent harness. |
| After workflow qualification | **BMad Loop decision** (`mcplab-bmad`) | Compare the existing workflow with BMad Loop on the same task and record the integration decision in OpenSpec. |
| After recovery qualification | **Multiple workers** | Run two isolated tasks, prove that only one attempt claims a task, recover on process loss and measure the mini-PC resource budget. |
| Later | **Platform qualification** | Qualify native ARM64 and artifact signatures, managed tunnel restart, and scoped read-only host diagnostics. |

## Release gate

Release evidence includes the exact Git SHA, an offline image check with fresh state, the workflow and recovery results, and rollback instructions. Production upgrades, releases and repository merges require operator confirmation.
