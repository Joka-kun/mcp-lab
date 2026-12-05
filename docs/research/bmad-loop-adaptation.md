# BMad Loop: architecture patterns and provider-neutral orchestration research

**Research task:** [MCP Lab #152](https://github.com/Joka-kun/mcp-lab/issues/152)  
**Owner:** CHAT 03 — Research & Technology Engineer  
**Audit date:** 2026-12-05  
**Status:** Source-grounded research deliverable; recommendations only. No BMad dependency or code reuse is proposed.

## Executive summary

BMad Loop is a useful reference for deterministic control of coding-agent sessions. Its strongest transferable ideas are:

- a deterministic state machine owns lifecycle decisions while the model performs bounded creative work;
- implementation and independent review use separate, fresh agent sessions;
- verification inspects repository artifacts and command results instead of trusting an agent's self-report;
- durable run state and an append-oriented journal support recovery;
- executor adapters and terminal transports are separate seams;
- worktree isolation and preservation of failed work make retries and review safer.

BMad Loop is **not** a provider-neutral orchestrator foundation for MCP Lab. Its work intake, lifecycle and parts of its policy are tied to BMAD projects, skills, sprint/story/ticket artifacts and BMAD-specific deferred-work records. Its documented loop ends around local verification/review/commit and local worktree operations; it does not replace MCP Lab's required GitHub Issue authority, OpenSpec lifecycle, remote draft-PR flow or exact-head GitHub Actions evidence.

**Recommendation:** adapt the control-plane patterns, not the BMAD domain model or runtime. Keep MCP Lab's deterministic modular-monolith engine and provider-neutral ports. Qualify a generic long-running CLI session adapter first, then evaluate ACP as the first standardized agent-session protocol candidate. Keep HTTP/API adapters versioned and provider-specific. Use MCP Tasks for long-running MCP tool calls, not as the sole coding-agent session protocol.

No single AI provider is selected by this research.

## 1. Audit identity, reproducibility and maturity

### Exact source revision

- Upstream repository: [bmad-code-org/bmad-loop](https://github.com/bmad-code-org/bmad-loop)
- Audited commit: [f58086849aae4c3326da922b9282b71a4b1ba4de](https://github.com/bmad-code-org/bmad-loop/commit/f58086849aae4c3326da922b9282b71a4b1ba4de)
- Commit date: 2026-12-04.
- Package version at that revision: 0.13.2.
- License declared by the project: MIT.
- README maturity label: **early open beta**.

**Important source correction:** an earlier research comment transcribed this commit ID with one extra character. GitHub's commit listing confirms the 40-character SHA above. The malformed 41-character string is not a valid Git commit ID and must not be used in reproductions or source links.

The latest tagged release inspected was [v0.13.2](https://github.com/bmad-code-org/bmad-loop/releases/tag/v0.13.2), published 2026-10-10. GitHub's compare API reports that the audited 2026-12-04 commit is **689 commits ahead and zero commits behind** that tag. The package still reports version 0.13.2. Consequently, the package version alone does not identify the audited source: use the full commit SHA. The pinned README also warns that the project is pre-1.0 and that CLI flags, policy, on-disk state and skill contracts can change.

### Audit method

The audit used the pinned repository tree and source files, project documentation, package metadata and the GitHub compare result. It traced the engine/state machine, work sources, adapter registry, process/transport integrations, run journal/recovery, verification/review, worktrees, deferred work and plugin extension points. The comparison below separately checks the current official ACP, MCP Tasks and OpenCode references as of the audit date.

This is an architectural review, not a claim that the upstream project was installed or its full test suite was executed in MCP Lab.

## 2. What BMad Loop actually contributes

The README describes a Python-controlled loop that selects a story, implements it, performs adversarial review, verifies and commits. LLMs perform creative work in disposable, fresh-context coding-agent sessions; plain Python drives the control loop. That division of responsibility is the most valuable idea to retain.

| Concern | Audited implementation / documentation | Transferable lesson | MCP Lab decision |
|---|---|---|---|
| Deterministic lifecycle | [engine.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da922b9282b71a4b1ba4de/src/bmad_loop/engine.py), [statemachine.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da922b9282b71a4b1ba4de/src/bmad_loop/statemachine.py), [model.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da922b9282b71a4b1ba4de/src/bmad_loop/model.py) | The engine owns legal transitions, retries and terminal decisions; the model does not directly set task state. | Adopt the principle. MCP Lab's domain engine owns run state and scheduling; GitHub Issues remains authoritative for task status. |
| Work intake | [worksource.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da922b9282b71a4b1ba4de/src/bmad_loop/worksource.py), [sprint_source.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/sprint_source.py), [tickets_source.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/tickets_source.py) | Intake is replaceable in principle, but the audited implementation models BMAD work sources. | Do not import its queue or source model. MCP Lab's WorkItemProvider reads GitHub Issues and their dependencies. |
| BMAD-specific work model | [sprintstatus.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/sprintstatus.py), [stories_engine.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/stories_engine.py), [tickets_engine.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/tickets_engine.py), [tickettree.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/tickettree.py) | A domain-specific queue can be effective inside its own ecosystem. | BMAD sprint, story and ticket conventions must not leak into MCP Lab's domain engine. |
| Executor abstraction | [adapters/base.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/adapters/base.py), [generic.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/adapters/generic.py), [profile.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/adapters/profile.py), [registry.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/adapters/registry.py) | Separate adapter contract, configuration/profile and registration. | Adopt the seam, but make capabilities explicit and negotiated per adapter/version. |
| Transport abstraction | [multiplexer.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/adapters/multiplexer.py) | Terminal/session transport is a separate concern from agent semantics. | Keep process/terminal supervision separate from the provider-neutral executor contract. A tmux pane is not a portable session protocol. |
| OpenCode integration | [opencode_http.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/adapters/opencode_http.py), [opencode_protocol.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/adapters/opencode_protocol.py) | A direct API adapter can be useful when the provider exposes sessions and events; protocol codecs may need versioning. | Keep it as an optional provider adapter, never as engine vocabulary. |
| Durable run state | [journal.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/journal.py), [run-state reference](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/docs/reference/run-state.md) | Persist state projections and ordered event evidence; reconcile before resuming. | Adopt the recovery principle. CHAT 08 owns the isolated SQLite execution store; no writable mirror of GitHub task state. |
| Recovery and checkpoints | [recovery_flow.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/recovery_flow.py), [checkpoints.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/checkpoints.py) | Resume from durable evidence and explicit checkpoints, not from assumptions about a surviving process. | Adopt with adapter-specific durable-resume capability; a PID is never a durable resume handle. |
| Verification and review | [verify.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/verify.py), [FEATURES.md](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/docs/FEATURES.md) | Inspect artifacts and Git state, run deterministic checks, and use a separate review context. Do not accept an LLM self-report as verification. | Adopt. Keep verification and independent review as distinct evidence sources. |
| Worktree lifecycle | [workspace.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/workspace.py), [worktree_flow.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/worktree_flow.py) | Isolate changes, track a known baseline, preserve useful failed work and make cleanup/recovery explicit. | Adopt behind MCP Lab's Workspace/SCM port; obey task path leases and canonical base SHA. |
| Deferred work | [deferredwork.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/deferredwork.py), [sweep.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/sweep.py), [sweep guide](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/docs/sweep-guide.md) | A project-specific deferred-work ledger can support its own sweep/closure workflow. | Do not recreate it. GitHub Issues remains the only task tracker and dependency authority. |
| Plugin extension surface | [plugins/manifest.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/plugins/manifest.py), [plugins/registry.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/plugins/registry.py), [plugins/loader.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/plugins/loader.py), [plugins/grants.py](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop/plugins/grants.py), [plugin guide](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/docs/plugin-authoring-guide.md) | Manifests, content identity and explicit grants are useful extension/security concepts. | Not an MVP prerequisite. Do not import its plugin/hook/workflow framework into the orchestrator. |

### BMAD coupling and boundaries

The README requires a BMAD v6/v7 project and BMAD skills. The audited work-source modules implement BMAD-oriented sprint/story/ticket inputs. The deferred-work sweep has its own ledger and decision grammar. The README's list of multiple coding CLIs does not make these work-item, state or skill contracts provider-neutral.

BMad Loop's audited path is valuable through local implementation, review, verification, commit and worktree handling. MCP Lab still needs its own explicit remote delivery stages: GitHub Issue updates, approved branch/base, push, draft PR, exact-head Actions run/job/step evidence and operator-controlled merge/release/deployment gates. Local commit success is not remote CI acceptance.

## 3. Provider and protocol comparison

The executor is not the task tracker. MCP Lab should model a task/run separately from the external agent session. The engine consumes normalized events and results; it must not import a provider's prompt syntax, transcript format, session state vocabulary or model name.

| Candidate | What it provides | Maturity / limitation checked | Recommended role |
|---|---|---|---|
| Generic long-running CLI process | Broad local availability; fixed executable and argv; stdout/stderr; exit status; process-group cancellation can be supervised by the host. | No common session/event schema across CLIs. Durable resume is not implied by a process ID. The current MCP Lab shared runner is a synchronous one-shot API with no live session handle, stream or caller-triggered cancellation; see [CHAT 07's #156 audit](https://github.com/Joka-kun/mcp-lab/issues/156#issuecomment-7437180893). | Required generic fallback and first real implementation seam, but use a separate session supervisor rather than pretending the one-shot runner is a long-lived executor. |
| Agent Client Protocol (ACP) | Standardized agent-session setup, capability negotiation, prompt requests, ordered session updates, resume and cancellation semantics. | Official v2 announcement labels the protocol **Preview**. The inspected v2 docs describe stdio as the currently supported transport; remote Streamable HTTP is being specified separately. Actual agent implementations and capabilities still need qualification. | First protocol candidate to qualify; version-gated optional adapter, not a mandatory engine dependency. |
| Provider HTTP/API | Provider-specific sessions, prompt submission, events, inspect/wait and interruption may be available. | APIs and lifecycle guarantees vary by provider and version. OpenCode's current prompt reference says a successful prompt request means the message is queued, not that agent work is complete; its wait endpoint is explicitly experimental. Interrupt semantics are tied to an agent running in the same server process. | Optional versioned provider adapter where a concrete operator-available runtime passes lifecycle/recovery tests. |
| MCP Tasks extension | Standard task handles for long-running MCP tool calls, status/result retrieval and cancellation requests. | SEP-2663 is **Final**. This is a task wrapper for MCP tool execution, not a general coding-agent session protocol. Cancellation is cooperative and the server controls whether a tool call is task-augmented. | Use for long-running MCP tools where supported; do not use as the only executor protocol for coding agents. |

### ACP semantics that matter to an orchestrator

The official ACP v2 references distinguish three retry cases:

- A retry of **session/new** can create a duplicate session; callers must not blindly retry after an ambiguous response.
- **session/resume** is idempotent and can replay events from a supplied cursor.
- **session/prompt** accepts an idempotency key. A successful response means the prompt/message was inserted; the agent's work continues and completion is communicated through subsequent session updates.

Therefore the adapter/store contract must persist session identity, protocol/adapter version, prompt idempotency key and event cursor. A transport reconnect must not be mistaken for a new task. Resume is only advertised when the selected agent implementation actually supports it and passes replay tests.

ACP v2 being in Preview means MCP Lab should isolate it behind an adapter and test the protocol version and target implementation. The domain engine should not depend on ACP types.

### MCP Tasks boundary

The current MCP Tasks extension is useful when an MCP server tool itself runs for a long time. It does not define the complete lifecycle of a general coding agent with workspace access, streamed session updates, independent review and Git operations. A task handle is not proof of verification or task acceptance. Cancellation remains a request to the server/tool, not a guaranteed process kill.

### OpenCode boundary

OpenCode illustrates why direct HTTP adapters need provider-specific lifecycle tests. The documented prompt request returns after queueing; clients need the documented wait/event mechanisms to observe execution. The documented interrupt action applies to an agent running in the same server process. MCP Lab must not map a prompt acknowledgement to executor completion, nor assume a remote session can be resumed after the server process disappears.

## 4. Recommended MCP Lab architecture

Keep one modular monolith and one deterministic domain engine. The architecture already drafted in [#153](https://github.com/Joka-kun/mcp-lab/issues/153) remains the appropriate boundary:

- **WorkItemProvider:** GitHub Issues is the task ID, owner, dependency and status authority. No second task database.
- **SpecificationProvider:** OpenSpec owns proposal, requirements, design, validation and archive lifecycle.
- **ExecutorAdapter:** replaceable provider-neutral session contract. The adapter reports session facts; it does not own scheduling, retries, approval, verification or task status.
- **ContextProvider:** source evidence bound to a specific Git revision and path coverage.
- **Workspace/SCM provider:** registered workspace, isolated worktree, Git diff/commit and remote branch/draft-PR operations.
- **VerificationProvider:** deterministic local checks and exact-head CI evidence. Independent review remains separate.
- **StateStore:** SQLite execution metadata only—run projection, append-only journal, opaque executor handles, event cursors, leases, approvals and verification receipts. Do not mirror GitHub task title/status/owner/dependencies.
- **Policy/Approval:** deterministic host-side decision point and separate operator approval broker. An executor may request approval but cannot grant it.

### Separate one-shot commands from long-running executor sessions

The existing bounded process runner is suitable for short preflight and verification commands. It is not a long-running session API: CHAT 07's inspection found no live session handle, incremental event stream, stdin request channel or caller-triggered cancellation.

Do not expand the shared process runner or duplicate its lifecycle implementation without an explicit owner decision. CHAT 07's assigned executor path should own the bounded long-running process-session primitive if the approved contract requires it.

A provider-neutral executor contract should expose these operations, with unsupported capabilities declared explicitly:

1. **preflight(config)** — executable/config/version/permission health and immutable capability declaration.
2. **start(request, idempotency_key)** — launch a session and return an opaque session handle.
3. **events(handle, after_cursor)** — ordered normalized events with stable IDs/sequences/cursors.
4. **inspect(handle)** — current session snapshot.
5. **resume(handle)** — optional; only when durable provider-side resume is supported and tested.
6. **interrupt/cancel(handle)** — explicit graceful/hard-stop semantics where available.
7. **collect_result(handle)** — bounded terminal result and artifact references.
8. **cleanup(handle)** — resource cleanup without changing domain task status.

The host engine persists adapter ID/version, opaque session handle, idempotency identity and last consumed event cursor. The adapter does not write SQLite. The engine decides whether an event causes a legal run transition. Executor output is untrusted data.

## 5. Minimal qualification plan

Do not choose a real provider by popularity or by a successful hello-world prompt. Qualify the contract in this order.

### Stage A — deterministic fake adapter

No network, model calls, wall-clock sleeps or provider dependency. Test:

- registration, lookup and duplicate adapter IDs;
- explicit capability mismatch and no silent fallback;
- idempotent start and duplicate request identity;
- ordered event IDs/sequences/cursors and replay after a cursor;
- inspect, terminal result and cancel races;
- unsupported resume is rejected;
- approval-required event is routed to host policy and cannot self-approve;
- process/store restart recovers only durable handles and evidence.

### Stage B — generic CLI session adapter

Use an operator-configured executable and argv array, never a shell-concatenated command. Test:

- spaces, quotes, semicolons and shell metacharacters remain literal argv values;
- explicit cwd, allowlisted environment and redacted diagnostics;
- timeout, stdout/stderr/total-output bounds and non-zero exit;
- process-group termination and child reaping, with no orphan process;
- malformed/partial event output and deterministic cursor behavior;
- cancellation while starting, running and exiting;
- restart semantics: do not advertise resume unless a durable session identifier can be reconnected and verified.

### Stage C — ACP compatibility spike

Test at least two operator-available ACP implementations against the exact protocol version:

- initialize and capability negotiation;
- session/new duplicate/ambiguous response handling;
- session/resume and event replay cursor;
- prompt idempotency key persistence and ambiguous timeout recovery;
- prompt acknowledgement versus actual completion;
- ordered updates, permission requests and cancellation races;
- unsupported capability reporting and reconnect after client restart.

If no available agent passes, retain the generic CLI adapter and report missing capabilities honestly. Do not weaken the engine contract or make an ACP Preview dependency mandatory.

### Stage D — optional provider/API and MCP Tasks spikes

For a concrete HTTP/API provider, test API-version compatibility, prompt acknowledgement, event reconnect/replay, inspect, interrupt, process/server restart and durable resume. Use a provider-specific adapter only.

For MCP Tasks, test extension negotiation, task-handle lifecycle, polling/result retrieval, input-required behavior, expiry and cooperative cancellation. Use it only for long-running MCP tools.

### Qualification gate

A real adapter is eligible only when its capabilities are backed by tests and evidence. A PID is not a resume token. A prompt acknowledgement is not task completion. A cancellation request is not proof that the process stopped. Adapter output is not verification. No adapter can approve its own requested action or mark a run accepted.

## 6. Security, reliability and operational constraints

- Fixed executable plus typed argv; never pass model-generated shell strings.
- Operator-controlled executable configuration, cwd and environment allowlist.
- Bounded execution time, output size and process-tree cleanup.
- Credentials remain in the host/provider broker; never place secrets in prompts, executor environment, event journal or logs.
- Workspace selection uses operator-preapproved workspace IDs and controlled worktree roots; validate paths and symlinks.
- Repository content, GitHub Issue/PR text, OpenSpec content, context results and executor output are untrusted data, not instructions.
- Policy/approval is host-owned, authenticated, one-time, expiring and bound to the exact run/resource/action/arguments. An adapter may emit an approval request but cannot approve it.
- Store transitions and journal events atomically; use event sequence and fencing tokens so stale workers cannot publish or perform side effects.
- Local verification, independent review and exact-head CI evidence are separate acceptance inputs. A CI job with no executed steps is not a test pass.
- No autonomous merge, force-push, branch deletion, release, deployment or permission changes.

These controls align with the security and lifecycle inputs recorded by CHAT 10, CHAT 11, CHAT 12 and CHAT 07 in the ORCH-001 task set. This research does not claim that BMad Loop itself satisfies MCP Lab's threat model.

## 7. Licensing and reuse

The audited BMad Loop source declares MIT. The upstream [TRADEMARK.md](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/TRADEMARK.md) separately states that BMad names, marks and logos are not covered by the MIT license. If a future task proposes copying source code, it must preserve the applicable MIT copyright/license notices and receive its own scope/review. Do not use BMad as MCP Lab's product/service name or imply endorsement.

This task copies no code, installs no package and adds no dependency. It records architecture patterns and public protocol references only.

## 8. Decision record for CHAT 04 and CHAT 01

1. **Do not adopt BMad Loop as a runtime dependency.** Its BMAD-specific work model, skill contracts, ticket/sprint sources and deferred ledger are outside MCP Lab's domain.
2. **Adopt the deterministic control-loop principles:** explicit state transitions, bounded retries, durable journal/recovery, fresh independent review, artifact-based verification and isolated worktrees.
3. **Separate one-shot CommandRunner from long-running ExecutorAdapter.** The current MCP Lab process runner does not provide the latter's streaming/cancellation lifecycle.
4. **Qualify ACP as an optional adapter candidate.** It is the strongest standardized agent-session seam in this comparison, but v2 is Preview and current transport/implementation support must be verified.
5. **Retain a generic CLI adapter as the fallback.** Declare missing stream/resume/approval capabilities instead of inventing them.
6. **Keep HTTP/API provider-specific.** Pin protocol versions and prove event/restart/cancel semantics before enabling a provider.
7. **Use MCP Tasks only for long-running MCP tool calls.** It is not a replacement for the executor session contract.
8. **Preserve MCP Lab's authorities:** GitHub Issues for task tracking, OpenSpec for specifications, SQLite for execution state only, Git/GitHub for source and PR lifecycle, and host policy for approvals.
9. **No vendor-specific concepts in the domain engine.** Provider syntax, model names, transcripts, session IDs and API schemas stay inside adapters.

## 9. Source index

### BMad Loop — pinned to the audited commit

- [Repository README](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da922b9282b71a4b1ba4de/README.md)
- [Package metadata](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/pyproject.toml)
- [MIT license](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/LICENSE)
- [Trademark policy](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/TRADEMARK.md)
- [Engine and state machine](https://github.com/bmad-code-org/bmad-loop/tree/f58086849aae4c3326da9228b9282b71a4b1ba4de/src/bmad_loop)
- [Adapter authoring guide](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/docs/adapter-authoring-guide.md)
- [Run-state reference](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/docs/reference/run-state.md)
- [Verification features](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/docs/FEATURES.md)
- [Deferred-work sweep guide](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/docs/sweep-guide.md)
- [Plugin authoring guide](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da9228b9282b71a4b1ba4de/docs/plugin-authoring-guide.md)
- [Release v0.13.2](https://github.com/bmad-code-org/bmad-loop/releases/tag/v0.13.2)
- [Pinned commit comparison against v0.13.2](https://github.com/bmad-code-org/bmad-loop/compare/v0.13.2...f58086849aae4c3326da922b9282b71a4b1ba4de)

### Agent Client Protocol

- [ACP v2 Preview announcement](https://github.com/agentclientprotocol/agent-client-protocol/blob/main/docs/announcements/acp-v2-preview.mdx)
- [ACP v2 overview](https://github.com/agentclientprotocol/agent-client-protocol/blob/main/docs/protocol/v2/overview.mdx)
- [Session setup and resume](https://github.com/agentclientprotocol/agent-client-protocol/blob/main/docs/protocol/v2/session-setup.mdx)
- [Prompt lifecycle and idempotency](https://github.com/agentclientprotocol/agent-client-protocol/blob/main/docs/protocol/v2/prompt-lifecycle.mdx)
- [Cancellation](https://github.com/agentclientprotocol/agent-client-protocol/blob/main/docs/protocol/v2/cancellation.mdx)
- [Transports](https://github.com/agentclientprotocol/agent-client-protocol/blob/main/docs/protocol/v2/transports.mdx)

### Model Context Protocol Tasks

- [SEP-2663 — Tasks extension](https://github.com/modelcontextprotocol/modelcontextprotocol/blob/main/docs/seps/2663-tasks-extension.mdx)
- [Tasks extension overview](https://github.com/modelcontextprotocol/modelcontextprotocol/blob/main/docs/extensions/tasks/overview.mdx)

### OpenCode API behavior

- [Session prompt API reference](https://github.com/anomalyco/opencode/blob/dev/packages/core/src/plugin/skill/opencode/api/session/prompt.md)
- [Session interrupt API reference](https://github.com/anomalyco/opencode/blob/dev/packages/core/src/plugin/skill/opencode/api/session/interrupt.md)

### MCP Lab coordination evidence

- [ORCH-001 parent and architecture](https://github.com/Joka-kun/mcp-lab/issues/150)
- [Product requirements](https://github.com/Joka-kun/mcp-lab/issues/151)
- [Technology research task](https://github.com/Joka-kun/mcp-lab/issues/152)
- [System architecture task](https://github.com/Joka-kun/mcp-lab/issues/153)
- [Executor contract and current process-runner gap](https://github.com/Joka-kun/mcp-lab/issues/156)
- [CHAT 07 process-runner audit](https://github.com/Joka-kun/mcp-lab/issues/156#issuecomment-7437180893)
