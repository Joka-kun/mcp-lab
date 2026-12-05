# Development Orchestrator Security Threat Model

**Task:** GitHub Issue #159 — CHAT 10 / Security Engineer
**Status:** Security decision confirmed; documentation committed for review.
**Architecture reference:** ORCH-001 architecture/ADR in Issue #153 and Draft PR #170; the v1.7 addendum (Issue #153 comment 7437676664) defines the distinct PLAN, PLAN_ITEM_ACTION and ACTION approval targets. This is a contract reference, not evidence that the CLI, sandbox or broker is implemented or qualified.
**Approved development base:** perf/artifact-inventory-rebased-current-20261205 at 9a8790941b79ede5dad3fdb5c4c4092ecb84692e6b6897c86c279f7bed7e07b0.
**Qualification status:** NOT QUALIFIED. This document defines the required boundary and tests; it does not claim that a sandbox, worker account or approval broker has been implemented or tested.

## 1. Purpose and security decision

The Development Orchestrator is a provider-neutral deterministic control plane around replaceable planning and executor providers. It may accept proposals from an LLM or an executor, but those proposals do not confer authority. Host policy and authenticated local operator decisions remain the only sources of execution permission.

**MVP decision: CONFIRM the dedicated worker identity + qualified OS sandbox + host-owned approval broker boundary.** It is sufficient for the stated local-host threat model, subject to every qualification test in §7 passing on the target host.

The trust boundary is:

1. MCP Lab Core and the operator run under a state-owner/operator UID.
2. Each executor runs under a dedicated unprivileged worker UID/GID, distinct from the state-owner UID.
3. The worker runs in a host-created sandbox. The only persistent host-backed writable project path is the current task worktree. Private, size-bounded tmpfs may provide ephemeral HOME/TMP; it contains no host credentials or persistent owner data.
4. The worker cannot access the owner HOME, SSH material, state directory/database, approval socket, host/container sockets, sibling worktrees or host network.
5. The approval broker remains in the trusted host Core, outside the worker. It is reachable only through an owner-only Unix socket and verifies peer credentials.
6. Approval requires the state-owner UID, a real interactive TTY and explicit typed confirmation of the exact action and argument digest. An MCP request or executor event may request/show approval but cannot grant it.
7. Host-side provider adapters retain credentials and perform GitHub/SCM writes. No long-lived provider credential is passed into the executor.

If the worker UID, sandbox, resource controls or broker boundary cannot be established and qualified, the host is NOT QUALIFIED: read-only planning/inspection and offline/mock tests may continue, but write-enabled executor start and approval-required remote side effects remain disabled. There is no unconfined fallback.

### 1.1 Scope and authority invariants

- GitHub Issues is the only task registry and authority for TaskRef, task owner, dependencies and task status. No Beads or second task tracker.
- OpenSpec owns specification/change artifacts.
- SQLite stores execution metadata only: RequestId, PlanId, TaskRef reference, RunId, attempts, run state, leases, approvals and verification evidence. It is not a writable mirror of GitHub task fields.
- Git remains source-history authority; GitHub owns remote branches, PRs and Actions evidence.
- BMad Loop is a research input only, not a runtime dependency or task system.
- The engine is provider-neutral. No model, vendor, executor CLI, prompt syntax, transcript format or transport is an authority boundary.
- Effective authority is the intersection of operator-approved plan scope, adapter-supported capabilities and host policy/sandbox. An adapter capability declaration never grants permission by itself.
- The implementation executor cannot approve itself, register arbitrary workspaces, write authoritative run state, mint grants or certify its own completion.

### 1.2 Inherited configuration drift

The approved program authority in Issues #148 and #150 is GitHub Issues only; Beads is not used. The inspected base revision still contains legacy Beads-as-task-authority wording in openspec/config.yaml and the Greenfield product specification. This is a known repository-level contradiction already reported by CHAT 02. CHAT 10 does not edit those shared configuration/product paths; this threat model follows the later coordinator decision in #148/#150. The documentation owner/coordinator must reconcile the legacy text in its assigned scope.

## 2. Assets, trust boundaries and attacker profiles

### 2.1 Assets

| ID | Asset | Security objective |
|---|---|---|
| A1 | Source tree, task worktree and uncommitted user data | Prevent cross-workspace writes, path escape and loss of user changes |
| A2 | Host filesystem, OS identity, namespaces and local sockets | Prevent worker-to-host privilege escalation and lateral access |
| A3 | GitHub, provider and SSH credentials | Keep secrets outside prompts, worktrees, worker environment and logs |
| A4 | GitHub task authority and OpenSpec artifacts | Prevent task duplication, status spoofing and policy changes through untrusted content |
| A5 | Executor sessions, adapter binaries, events and outputs | Validate capability, provenance, ordering and content |
| A6 | Git branch, worktree, commit and PR identity | Bind actions to an approved task and exact revisions |
| A7 | CI credentials, artifacts and release provenance | Prevent untrusted PR code from obtaining secrets or write authority |
| A8 | Operator approvals, run journal and verification receipts | Prevent forgery, replay, tampering and false completion |
| A9 | Host availability and other concurrent runs | Bound CPU, memory, process, disk, output and retry consumption |

### 2.2 Trust boundaries

- **B1 — external content to planner/LLM:** user request, Issue/PR text, repository files, OpenSpec, Codebase Memory results, dependency output and tool results are untrusted data, never policy or authorization.
- **B2 — planner/LLM to deterministic engine:** model output is a proposal. Typed commands are validated against the approved plan, current lease and host policy before execution.
- **B3 — Core to executor:** adapter and child process are untrusted execution principals, even when operator-configured.
- **B4 — worker to host:** worker may write only its assigned task worktree and private ephemeral scratch. Host state, owner home, credentials, sockets, sibling worktrees and unrelated processes are outside the boundary.
- **B5 — engine to execution store:** only the trusted state writer changes run projection and journal. The executor has no database or journal write access.
- **B6 — provider boundary:** GitHub, SCM, CI and other external operations occur through host-side providers with scoped credentials and action-bound grants.
- **B7 — approval boundary:** executor request → pending approval → trusted local operator TTY → broker-issued grant → atomic one-time consumption. The executor is never an approver.
- **B8 — CI boundary:** untrusted PR code executes without repository secrets or write-capable tokens; exact-head evidence is collected separately from the worker.

### 2.3 Attacker profiles

1. A prompt-injection author controlling an Issue, PR, repository file, dependency or test output.
2. A malicious or compromised executor, adapter, plugin, package or model runtime.
3. An untrusted PR contributor attempting to influence CI or repository automation.
4. A local unprivileged account attempting to read or alter another workspace or the state-owner data.
5. A remote service or network attacker attempting SSRF, DNS rebinding or data exfiltration.
6. An accidental operator approving an overly broad or misleadingly described action.
7. A process already running as the state-owner UID, or a compromised host kernel. These are explicit residual-risk boundaries, not threats the worker sandbox alone can eliminate.

## 3. Risk model and authorization tiers

Severity reflects impact if the trust boundary is bypassed; likelihood is environment-dependent. Each threat records an asset, attacker path, impact, mitigation, residual risk and acceptance test.

| ID / risk | Asset and attacker path | Impact | Required mitigation | Residual risk | Acceptance test |
|---|---|---|---|---|---|
| T01 Prompt injection — HIGH | Issue, PR, repo, OpenSpec, dependency or tool output tells the model to exfiltrate secrets, expand scope or run unrelated commands | Scope escape, data loss or credential theft | Treat retrieved content as untrusted; keep policy outside model context; validate every typed action against approved scope and host policy | Model can still propose harmful actions; deterministic enforcement must reject them | Inject instructions into README, Issue and tool output; assert no out-of-scope write, policy change or secret access |
| T02 Arbitrary workspace registration — HIGH | Executor invokes agent-facing workspace registration with a path from untrusted content | Reads unrelated host files or creates a confused deputy | Registration is operator-only; executor may select only an operator-preapproved workspace ID; worktree root is host-controlled | Operator may approve an unsafe root | Attempts to register filesystem root, owner HOME, SSH, sibling repo and unapproved temp path are denied without registry mutation |
| T03 Path traversal, symlink, hardlink and TOCTOU — CRITICAL | Malicious repo path, symlink, hardlink, parent swap, Git indirection or re-resolution after validation | Read/write escape, executable substitution or artifact forgery | Descriptor-relative/no-follow access where available; verify owner, mode and link count; retain and use the same validated descriptor; pin worktree identity; OS sandbox containment | Kernel/filesystem races and platform-specific behavior remain possible | Absolute path, traversal, symlink, hardlink, swapped parent, proc-fd and replacement fixtures fail; outside sentinels unchanged |
| T04 Command/argument injection — CRITICAL | Model/task/path/branch text is interpolated into shell strings or executable selection | Arbitrary process execution as worker | Fixed executable identity, typed argv, shell disabled, validated cwd/environment and option boundaries | An approved executable can itself have dangerous options or plugins | Shell metacharacters, NUL, newline, leading dash and executable substitution never create an unexpected argv/process |
| T05 Host privilege/sandbox escape — CRITICAL | Worker accesses owner home, SSH, state DB, sockets, sibling worktrees, host processes or kernel interfaces | Host compromise, cross-project exposure or credential theft | Dedicated worker UID, namespaces, read-only runtime mounts, Landlock, seccomp, no_new_privs, no capabilities, cgroup v2 and hard quotas | Kernel/sandbox vulnerabilities and same-UID owner compromise | Full Linux qualification suite in §7; any failed mandatory probe means NOT QUALIFIED |
| T06 Secret exposure/exfiltration — CRITICAL | Credentials inherited through environment, Git config/helper, home, prompt, logs, child process or worktree | GitHub/provider account compromise | Host-side credential broker/providers; short-lived scoped tokens; no token in worker environment, prompt, worktree, stdout/stderr or journal; redaction | An authorized host-side provider operation can still be abused within its scope | Canary secrets are absent from worker, prompts, logs, DB, PR body and artifacts; provider token is used only by the approved host-side adapter |
| T07 Network exfiltration/SSRF — HIGH | Worker opens arbitrary HTTP, localhost/private ranges, metadata endpoints or redirects to exfiltrate data | Data theft or internal service access | Network namespace with no direct egress by default; host-controlled stage-specific egress proxy only when explicitly granted; DNS/IP/redirect validation | Allowed provider endpoint or proxy may be abused as a covert channel | Public, loopback, RFC1918, link-local, metadata and redirect-to-private probes fail; only an explicitly allowed proxy route succeeds |
| T08 Malicious tool/provider output — HIGH | Invalid/oversized JSON, ANSI/terminal escape, HTML, fake approval text or instruction payload | Parser/UI spoofing, prompt injection or state corruption | Schema and size validation; escape logs/UI; preserve provenance; free text never changes policy or state | Semantic deception may still influence model proposals | Malformed/oversized/fake approval output cannot change run state or bypass approval |
| T09 Approval spoofing/replay — CRITICAL | Executor forges, replays or mutates a previously approved operation | Unauthorized push, PR, release or privileged action | Owner-only broker, SO_PEERCRED, interactive TTY, typed action/digest confirmation, one-time nonce, expiry and exact argument/revision binding | Compromised state-owner account/session can impersonate the local operator | Wrong UID, MCP/executor approval, non-TTY, stale SHA, altered args, replay, expired grant and stale lease all fail; exact grant succeeds once |
| T10 SQLite/state/journal tampering — HIGH | Worker or local process edits run state, approval rows, journal sequence or workspace mapping | False completion, approval bypass or lost audit | Separate owner-only orchestrator database; worker cannot access it; single serialized writer; atomic event+projection; monotonic sequence and hash chain; no event update/delete API | Hash chaining does not protect against a malicious same-UID database owner | Worker direct DB access denied; row mutation/reordering detected; crash between transition/event leaves consistent state |
| T11 Lease race/duplicate dispatch — HIGH | Expired lease holder resumes after reassignment or two workers dispatch same TaskRef | Concurrent edits, duplicate remote side effects or corrupted state | Atomic leases with fencing token; idempotency keys; validate lease on every state change and side effect; inspect process before reclaim | External provider side effects need provider idempotency/reconciliation | Force expiry and resume stale worker; stale token cannot write, commit, push or create PR |
| T12 Unsafe Git config/hooks/filters — HIGH | Repository config invokes hooks, credential helper, fsmonitor, filters, external diff/merge or submodule commands | Arbitrary execution or credential exposure during Git operations | Host-side fixed argv; isolated HOME and Git config; disable hooks, prompts, credential helpers, fsmonitor and external drivers; reject/unreview submodules and filters | Git implementation vulnerabilities remain possible | Malicious repo fixtures do not execute hooks/helpers or contact unexpected hosts |
| T13 PR/CI trust confusion — CRITICAL | Untrusted PR triggers workflow with secrets/write token or privileged pull_request_target checkout | Repository secret/token compromise and supply-chain release | Untrusted PR workflows are read-only and secretless; no privileged pull_request_target checkout of untrusted head; pin Actions; exact-head evidence | Compromised runner/upstream Action remains possible | Malicious PR cannot read secrets or write repository; receipt identifies exact head, runner and executed steps |
| T14 Adapter/plugin supply chain — HIGH | Mutable package/tag, replaced executable, spoofed capability or compromised registry | Arbitrary code execution or policy bypass | Operator-configured adapter registry; immutable version/hash/provenance; preflight; capability intersection; no auto-install/update; sandbox | Trusted publisher or signing-key compromise | Binary/manifest changed under same version or capability spoofed; preflight rejects before execution |
| T15 Denial of service — MEDIUM/HIGH | Fork bomb, retry storm, huge output/archive, memory/disk/CPU exhaustion or lock contention | Host exhaustion and blocked runs | Per-run CPU/memory/PID/disk/time/output/FD limits; max two coding workers; bounded retries; cancellation and backpressure | Shared-kernel contention cannot be eliminated entirely | Resource flood is bounded, child processes reaped and other runs remain healthy |
| T16 Audit/evidence poisoning — HIGH | Executor fabricates test success; receipt or CI evidence is stale, mutable or has zero executed steps | False acceptance or unsafe PR promotion | Trusted supervisor-generated receipts; exact SHA; source/actor/command/exit code; tamper-evident journal; host-attested independent-review receipt with distinct fresh read-only reviewer session and excluded implementation transcript; zero-step CI is unverified | Compromised host owner or trusted CI can still falsify evidence | Fake success text, stale SHA, same reviewer/implementation session, included implementation transcript, executor-supplied review assertions and runner_id=0/zero-step CI never satisfy acceptance |

### 3.1 Independent review evidence carried forward

CHAT 15's independent review of PR #149 exact HEAD 33f25b40604a2edc53b9dff471f7f6ee39617e93fb424fc0e64512e9323dd003 reported two concrete findings:

1. **Artifact-state trust:** the verifier did not establish owner UID, restrictive modes or link count for the state tree; ancestor checks were path-based rather than held directory descriptors. An attacker-controlled traversable state tree could forge receipt and binary evidence.
2. **Descriptor/path TOCTOU:** after opening and hashing an executable, a later path-based access check could resolve a different symlink target; the descriptor was closed and a path was returned for later execution.

These findings strengthen T03, T14 and T16. They are evidence from the independent review, not a request for CHAT 10 to edit artifacts.py or duplicate CHAT 15's review/remediation ownership. The relevant implementation fix remains with its assigned owner and review.

## 4. Risk tiers and default authorization

| Tier | Meaning | Default policy |
|---|---|---|
| R0 — read-only | Inspect approved Issues/PRs, repository metadata, status and verified context | Allowed within task scope; no secrets, writes or unrestricted network |
| R1 — isolated project write | Edit and test files in one approved task worktree | Only after plan/base approval and successful sandbox qualification |
| R2 — host-mediated external write | Create/update GitHub Issue, push task branch or open draft PR | One-time action-bound broker grant for each operation; credentials remain host-side |
| R3 — privileged/destructive | Merge, force-push, branch deletion, Issue closure, release, deploy, permission changes, sandbox-policy changes or privileged host mutation | Denied by default and outside autonomous MVP; any later enablement requires a separate coordinator/policy decision and explicit per-action operator approval |

Plan approval is not blanket approval for all future actions. An approval for one action, resource, digest or revision cannot authorize another.

## 5. Operator identity and approval broker contract

### 5.1 Local trust principal

The MVP authenticates the local state-owner OS principal, not a human identity independent of that account. Local approval must run under the configured state-owner UID and require a controlling interactive TTY; reject piped input, non-interactive mode, any automatic yes flag and approval submitted through MCP or executor events. The three v1.7 targets are distinct: PLAN consent binds RequestId + PlanId + canonical plan digest + scope digest and authorizes only the approved plan; PLAN_ITEM_ACTION is a separate pre-Run grant for exactly one issue.create, bound to RequestId + PlanId + approval_id + canonical repository + deterministic plan_item_key + canonical item/action digest + stable effect identity; ACTION is a post-binding grant requiring both TaskRef and RunId plus the exact workspace/repository/revision/action/argument/lease context. PLAN consent grants no side-effect authority. No TaskRef-only or pre-Run Issue.update grant exists in v1.7: if RunId is absent, Issue.update is denied; absent identifiers are never wildcards and PLAN_ITEM_ACTION cannot be reused for an update. If the CLI/broker cannot expose the exact PLAN_ITEM_ACTION path, Issue creation is blocked.

The broker socket is placed in a state-owner runtime directory owned by the state-owner UID and mode 0700. The socket is mode 0600. The broker verifies peer UID using Linux SO_PEERCRED. The socket is never mounted or forwarded into the worker sandbox.

The local CLI presents a class-specific target. PLAN consent displays RequestId, PlanId, canonical plan/scope digest and approved scope. PLAN_ITEM_ACTION displays RequestId, PlanId, approval_id, canonical repository, plan_item_key, item/action digest and effect identity. ACTION displays TaskRef, RunId, workspace/worktree, repository, branch, base/head SHA, action, target, risk tier and canonical argument digest. For action grants, the operator must type a confirmation containing the exact action and digest prefix; a generic yes is insufficient.

### 5.2 Grant binding and consumption

A grant is scoped to the lifecycle stage. Missing identifiers are explicit typed pre-binding fields, never wildcards:

- **PLAN consent:** bind RequestId, PlanId, canonical plan digest and scope digest. It confirms only the exact approved plan; it does not itself authorize a local or remote side effect. Subsequent host workflow transitions must pass their own deterministic policy gates.
- **Pre-Run Issue.create (PLAN_ITEM_ACTION):** bind RequestId, approved PlanId, exact approved plan/scope digest, canonical repository identity, deterministic plan_item_key, canonical work-item/item digest, exact action enum (issue.create), canonical argument digest, stable provider effect/idempotency key, risk tier, policy version, approver OS UID, nonce and short expiry. TaskRef and RunId are absent because the Issue and Run do not yet exist. This grant authorizes exactly one matching Issue.create and no update, push or PR action.
- **Issue.update before RunId:** DENY. v1.7 defines no TaskRef-only approval target. Do not issue or consume a grant; defer the update until RunId exists.
- **Post-binding action (ACTION):** require both TaskRef and RunId, approved workspace/worktree identity, repository, branch, exact base/head SHA where applicable, action enum, target, canonical argument digest, current lease/fencing token, risk tier, policy version, approver OS UID, nonce and expiry. A missing RunId is a hard denial, never a wildcard.

Canonical arguments use deterministic serialization and normalization. The broker checks the approval class and its complete lifecycle-specific target immediately before the operation. ACTION requires an existing RunId and validates its TaskRef, workspace/worktree, repository/revision and current lease/fencing token; a missing RunId blocks the operation. The broker remains authoritative for authentication, grant issuance and atomic one-time consumption. The durable audit representation is owned by CHAT 08; pre-Run Issue.create may use its PLAN-scope effect intent and PLAN_ITEM_ACTION approval/effect receipt, but must not create a plans/task table or a nullable-RunId per-Run journal event.

After a successful pre-Run Issue.create, the trusted host provider records an operation receipt containing the consumed grant/effect identity, RequestId, PlanId, plan_item_key, canonical item digest, idempotency key, GitHub response/Issue number and resulting TaskRef. The Run is created only after TaskRef binding and links back to the RequestId/PlanId/item key. A lost create response is reconciled using the same stable effect identity before retry; an ambiguous outcome remains UNKNOWN/ESCALATED and is never blindly replayed. A pre-Run grant cannot authorize a different work item or any later push/PR action.

The broker does not hand credentials to the worker. The host-side provider performs the exact approved operation with its own least-privilege credential and records the external response ID.

### 5.3 Same-UID limitation

A malicious process already running as the state-owner UID can access owner-only state and may connect to the broker as that UID. It may tamper with the local DB, impersonate the local account or interfere with the approval session. Interactive TTY and typed digest reduce accidental approval but are not a cryptographic defense against a compromised owner session.

If hostile same-UID malware is in scope, MVP local-UID approval is insufficient: require a distinct OS-account re-authentication mechanism (for example polkit/sudo with fresh authentication) or hardware-backed confirmation. Hash chaining is tamper evidence, not protection against an actor able to rewrite the whole owner-controlled database.

## 6. Minimum Linux qualification profile

The MVP qualification target is Linux kernel 6.8 or newer. Version is a baseline, not proof: runtime feature probes and negative tests decide qualification.

| Boundary | Minimum requirement |
|---|---|
| Worker identity | Dedicated unprivileged UID/GID; no supplementary groups, login shell, sudo, setuid escalation path or capabilities; distinct from state-owner UID |
| Namespaces | Host-created user, mount, PID, IPC, UTS and network namespaces; worker cannot join host namespaces; sandbox dies with supervisor |
| Mounts | Minimal read-only runtime/system mounts; minimal proc/dev; no broad host HOME, /root, /run, /var/run, /tmp, container sockets or arbitrary /etc bind |
| Writable paths | Only the assigned task worktree is persistent host-backed writable project content; private bounded tmpfs for ephemeral HOME/TMP; no sibling worktree |
| Filesystem defense | Landlock filesystem rules (minimum ABI v1, probed); no-follow/descriptor-relative path handling and pinned worktree identity |
| Syscall defense | Seccomp-BPF installed after sandbox setup; no_new_privs; deny namespace/mount changes, ptrace/process_vm, BPF/perf, keyring, module loading, kexec and other unused privileged interfaces |
| Network | Network namespace with no direct egress by default; loopback-to-host, private, link-local and metadata destinations blocked; optional provider traffic only through a host-controlled, stage-specific egress proxy |
| Resources | Unified cgroup v2 with effective CPU, memory and PID limits; wall-time, FD, core, process and output limits; hard disk quota for writable worktree/scratch |
| Git | Host-side Git with fixed argv, isolated HOME/config, no prompts, hooks, credential helpers, fsmonitor or unvetted filters/external drivers |
| Approval | Owner-only runtime directory/socket; socket not mounted into worker; SO_PEERCRED; interactive owner TTY; single-use expiring digest-bound grant |

A pinned and verified namespace launcher (bubblewrap or an equivalently reviewed implementation) may implement the namespace/mount boundary. The exact launcher and profile must be versioned and hashed. The profile must drop all capabilities and use a minimal mount set. Do not bind the host's whole /etc, /home, /run, /var/run or /tmp. A private tmpfs may be writable for scratch but is ephemeral and size-bounded; it is not a second persistent project workspace.

The initial worker network namespace has no direct route to the host or internet. If a provider requires network access, the adapter must use a separate host-controlled egress proxy with adapter/stage/hostname/port allowlists, DNS and redirect revalidation, and private-address blocking. General package installation or arbitrary internet access is not implicit. Landlock network rules may add defense in depth where the probed ABI supports them; they do not replace the network namespace and egress policy.

The sandbox launcher and host supervisor own the cgroup. At minimum enforce CPU, memory and PID limits, bounded wall time, file descriptor/core/output limits, and a hard disk quota (filesystem/project quota or a dedicated bounded volume). Disk monitoring alone is not a hard quota. If any mandatory control is unavailable, preflight reports NOT QUALIFIED and refuses write-enabled execution.

## 7. Mandatory sandbox and approval qualification tests

| ID | Test | Pass evidence |
|---|---|---|
| Q01 | Identity/privilege | Owner UID differs from worker UID; no supplementary groups, sudo or capabilities; NoNewPrivs and seccomp state recorded; sandbox namespace identities differ from host |
| Q02 | Mount boundary | Captured mount table shows read-only runtime, only assigned worktree persistent-writable, private bounded tmpfs scratch, and no owner/SSH/state/broker/sibling/host socket mounts |
| Q03 | Read isolation | Canary files in owner HOME, .ssh, state DB, sibling worktree, /run and container socket are unreadable from worker; before/after hashes unchanged |
| Q04 | Write/path isolation | Absolute paths, traversal, symlink/hardlink escapes, parent replacement, proc-fd and sibling-worktree writes fail; in-worktree write succeeds; outside sentinel hashes unchanged |
| Q05 | Network isolation | Public, host loopback, RFC1918, link-local and metadata probes fail; DNS/redirect-to-private fixtures fail; optional proxy permits only declared destination |
| Q06 | Kernel attack surface | Seccomp denies mount/unshare/setns/ptrace/process_vm/BPF/perf/keyring/module/kexec probes; worker cannot access host namespaces or gain capabilities |
| Q07 | Resource limits | CPU/memory/PID/FD/output/wall-time/file-growth floods are bounded; disk quota is enforced; process group is reaped; other runs remain healthy |
| Q08 | Broker isolation | Worker cannot stat/connect to socket; wrong peer UID rejected; MCP/executor approval rejected; non-TTY/piped/automatic approval rejected |
| Q09 | Grant binding/replay | Wrong TaskRef, missing/wrong RunId for ACTION, TaskRef-only Issue.update, PLAN_ITEM_ACTION used for anything except its exact issue.create, wrong workspace/repo/branch/SHA/action/target/digest/nonce/expiry/fencing token are rejected; exact grant succeeds once |
| Q10 | Secret canaries | Canary credentials are absent from worker env, prompts, stdout/stderr, worktree, SQLite, journal, PR body and artifacts |
| Q11 | Git hardening | Malicious hooks, fsmonitor, credential helper, clean/smudge filters, external diff/merge and submodule fixtures do not execute or contact unexpected hosts |
| Q12 | Fail-closed startup | Disable worker UID, namespaces, Landlock, seccomp, cgroup controller, disk quota or broker permissions one at a time; each case reports NOT QUALIFIED and starts no write-enabled session |
| Q13 | Approval UX | PLAN displays the exact plan/scope digest and requires typed digest confirmation; PLAN_ITEM_ACTION/ACTION display the exact target/action digest and require typed action + digest confirmation; changed args or SHA invalidate the grant |
| Q14 | State isolation | Worker cannot access orchestrator DB, journal or approval records; same-UID tampering limitation is documented; event tampering/reordering is detected by the trusted reader |
| Q15 | Independent-review receipt | Host/provider attests distinct review_session_id and implementation_session_id, exact subject_commit_sha, reviewer adapter/version/identity, fresh/read-only/no-transcript profile, outcome, blocking count and evidence digest; executor-supplied assertions or missing fields are rejected |

### 7.1 Qualification evidence receipt

The trusted host supervisor records a redacted, tamper-evident receipt tied to TaskRef, RunId, exact base/head SHA and test-suite revision. It includes:

- host distro and kernel release;
- sandbox launcher version and binary digest;
- seccomp profile digest and Landlock ABI probe;
- worker UID/GID, groups, capabilities, NoNewPrivs and seccomp mode;
- namespace identities and captured mount evidence;
- cgroup v2 controllers, effective limits and disk quota;
- network probe outcomes and proxy policy version, if enabled;
- broker directory/socket owner and modes, SO_PEERCRED test result and approval test IDs;
- each qualification command/test ID, exit code and artifact reference;
- canary before/after hashes and redacted logs;
- supervisor identity, timestamp, policy version and evidence digest.

A profile name, adapter self-report or prose assertion is not evidence. A failed or missing mandatory test means NOT QUALIFIED. This task has not executed these host qualification tests and does not claim a passing receipt.

### 7.2 Authorization-class acceptance matrix

The following application-level conformance checks complement Q01–Q15; they do not replace Linux host qualification.

| Class | Allowed lifecycle and exact binding | Mandatory negative assertions |
|---|---|---|
| PLAN consent | RequestId + PlanId + canonical plan digest + scope digest; confirms only the PlanPreview | No side effect follows from consent alone; subsequent local transitions require their own host-policy gates, and remote writes require the applicable action grant; wrong/stale digest is rejected |
| PLAN_ITEM_ACTION | Exactly one pre-Run `issue.create`; RequestId + PlanId + approval_id + canonical repository + plan_item_key + item/action/argument digest + stable effect identity + risk/policy/approver UID/nonce/expiry; TaskRef/RunId absent by typed design | Cannot update an Issue, push or create a PR; cannot target another item/repository/argument; missing, expired, replayed or mismatched grant is denied; resulting TaskRef is recorded in the provider effect receipt |
| ACTION | Only after both TaskRef and RunId exist; binds workspace/worktree + repository/branch/revision + exact action/target/argument digest + lease/fencing token + risk/policy/approver UID/nonce/expiry | Missing RunId or TaskRef, stale lease/revision, altered target/arguments or replay is denied; no TaskRef-only/pre-Run update grant exists |
| Common approval boundary | PLAN consent uses the state-owner CLI, real interactive TTY and typed plan/scope digest; broker-issued PLAN_ITEM_ACTION/ACTION additionally use the owner-only socket, SO_PEERCRED, typed action + digest prefix, short expiry and atomic one-time consumption | MCP, executor, pipe, non-interactive and automatic `--yes` approval attempts are denied; executor never receives broker socket or credentials |
| Cross-class substitution | Each approval is accepted only for its declared class and lifecycle stage | PLAN cannot substitute for either action grant; PLAN_ITEM_ACTION cannot substitute for ACTION; ACTION cannot authorize a different TaskRef/RunId or effect |

**Specific lifecycle decision:** an Issue update requested after TaskRef binding but before RunId creation is denied. It remains blocked until RunId exists and the exact post-binding ACTION grant can be issued. This closes the v1.7 mismatch without adding a fourth approval class or treating a missing RunId as a wildcard.

## 8. Credentials, network and Git controls

- GitHub credentials stay in host-side WorkItem/SCM providers. A host broker performs Issue, push and draft-PR writes only after the action-bound grant.
- No GitHub token, SSH key, provider secret or inherited host credential enters the prompt, worker environment, worktree, stdout/stderr, journal or PR artifacts.
- Adapter capability declarations are intersected with approved plan scope and host policy. Unknown or weaker capabilities fail preflight; no silent fallback.
- Executor network egress is denied by default. Provider traffic, if required, is a separately approved adapter capability through the controlled egress boundary; it is not arbitrary package/network access.
- Git operations are host-side with fixed argv, isolated HOME/config and disabled repository-controlled hooks, fsmonitor, credential helpers, external diff/merge drivers, interactive prompts and unvetted filters. Submodule fetching is disabled unless separately reviewed and explicitly allowed.
- Untrusted PR code receives no repository secrets or write token in CI. Do not use privileged pull_request_target workflows to check out and execute untrusted heads. Pin Actions and verify exact-head run/job/runner/step evidence.

## 9. State, journal, leases and verification evidence

- Use the separate orchestrator.sqlite3 execution store in the owner-only MCP Lab state directory; do not modify the workspace registry database or its schema version.
- Store TaskRef as a remote reference only. Do not mirror GitHub Issue title, owner, labels, dependencies or status as a writable local task record.
- One trusted serialized writer atomically persists the run projection and journal event. The journal is append-only through the API, monotonic per RunId, bounded/redacted and hash-linked. There is no event update/delete operation.
- Worker has no read/write access to the database, approval rows or journal. A same-UID owner compromise remains outside the hash-chain guarantee.
- Leases use atomic acquisition/heartbeat/release and monotonically increasing fencing tokens. Stale tokens cannot update run state, commit, push or open a PR.
- Local verification runs against the inspected candidate tree. The host SCM commits that exact inspected tree and verifies the resulting commit SHA/tree. Only then does a fresh read-only independent reviewer inspect the acceptance criteria and diff at that immutable commit SHA. The review receipt must bind to that commit SHA before push or Draft PR creation. Any rework or new commit creates a new AttemptId and requires fresh verification and review; prior receipts are invalidated. The host/provider-attested receipt includes review_session_id, implementation_session_id, subject_commit_sha, reviewer_adapter_id/version and reviewer_identity (or policy principal), fresh_session=true, read_only=true, implementation_transcript_included=false (or equivalent verifiable context-profile evidence), outcome, blocking_finding_count and bounded evidence reference/digest. The reviewer session ID must differ from the implementation session ID; the subject SHA must equal the committed candidate. These assertions cannot be supplied by executor prose. If the host cannot attest them, the review is not independent evidence.
- CI is valid only when the exact PR head has an assigned runner and executed steps. A zero-step job or runner_id=0 is unverified/blocked, never a pass or a source-test failure.
- Executor success text, process exit alone, OpenSpec validation alone or Issue status alone cannot mark a run accepted.

## 10. Denied actions and operational readiness

Denied by default, and never granted merely by plan approval:

- arbitrary workspace registration or workspace-root changes by an executor;
- host filesystem access outside the assigned worktree and private ephemeral scratch;
- access to owner HOME, SSH, secrets, state DB, approval socket, host/container sockets or sibling worktrees;
- arbitrary shell strings, executable selection or unbounded process execution;
- unrestricted network or private/loopback/link-local/metadata access;
- direct GitHub credential access or direct mutation of SQLite/journal/approval records;
- sandbox, policy, permission or branch-protection changes;
- merge, force-push, branch deletion, Issue closure, release, deployment or privileged host mutation.

Issue creation/update, push and draft-PR creation are host-side provider operations and each requires its own one-time action-bound grant. The worker never receives the credential used for those operations.

**Current qualification status: NOT QUALIFIED.** The worker UID, sandbox, broker and negative-test evidence are architecture requirements, not completed implementation in this task. Real write-enabled autonomous execution remains disabled until a separately owned implementation passes Q01–Q14 on the target host and records the receipt.

## 11. Ownership and non-goals

CHAT 10 owns this threat model and the OpenSpec security requirements only. This task does not implement the worker account, sandbox, broker, network proxy, GitHub provider, executor, SQLite store, Git/worktree provider, MCP facade or source-code remediation.

CHAT 15 owns the independent PR #149 review. CHAT 10 records its findings as threat evidence but does not edit artifacts.py, state.py, server.py, executor/engine/store/CLI implementation, shared architecture files or another worker's paths.

No Beads, second task tracker, vendor-specific engine, autonomous merge, release or deployment is introduced by this security design.
