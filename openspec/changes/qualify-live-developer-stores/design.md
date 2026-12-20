## Context

The live task adapter selects an existing store under the maintenance and workspace gates. Its closed-registry owner already stages and validates native initialization. The Codebase Memory adapter currently resolves product-relative manifest, executable and state paths that do not match the live Core's pinned artifact and private registry layout.

## Decisions

- Reuse the native Beads owner staging and validation path. For a registered workspace without local history, acquire the shared maintenance barrier and exclusive per-workspace gate, recheck source identity and competing stores, initialize with the pinned binary in the sandbox, then atomically publish the private store. Subsequent operations use the existing shared gate.
- Resolve the Codebase Memory binary and artifact identity from the pinned live installation and keep graph data and receipts under the private state root. Preserve the existing clean-HEAD, coverage and post-index checks. Do not write into the source checkout or trust an absent receipt.
- Keep qualification evidence tied to the exact pinned component and verified platform. Exercise native workflows in disposable state. Record only checks actually completed and retain pending requirements when evidence is incomplete.

## Failure and recovery

Refuse unsafe paths, conflicting stores, changed bindings and concurrent initialization. Clean up unpublished stages and retain any published valid store on retry. Do not create state on reads. A failed index must leave the last verified receipt intact. Live rollout and any operator-owned data migration require separate approval.

Workspace orientation uses bounded section previews and committed regular entry points independent of the selected harness. A dedicated coordinator dispatches through the Broker with read-only project mounts. The isolated worker imports the base tree into a synthetic commit so a configured Git diff check examines only candidate changes. Full Rust tests remain required in CI.
