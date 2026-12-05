from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from dataclasses import replace

from mcp_lab.orchestrator.executors import (
    ApprovalResponse,
    ArtifactRef,
    Capability,
    CliAdapterConfig,
    CliExecutorAdapter,
    EventKind,
    ExecutionBudget,
    ExecutorOutcome,
    ExecutorRegistry,
    FakeExecutorAdapter,
    HostExecutionAuthorization,
    SessionState,
    StartRequest,
    TaskBrief,
    WorktreeContext,
    make_start_idempotency_key,
)
from mcp_lab.orchestrator.executors.protocol import (
    EventCursorExpired,
    IdempotencyConflict,
    ResultUnavailable,
    StartResolutionState,
    UnsupportedCapability,
    start_request_digest,
)


BASE_SHA = "a" * 40
HEAD_SHA = "b" * 40
PLAN_DIGEST = "c" * 64
SCOPE_DIGEST = "d" * 64


class DirectTestLauncher:
    """Test-only launcher; production must inject a qualified sandbox launcher."""

    def __init__(self, qualified_profiles: frozenset[str] = frozenset({"test-sandbox"})) -> None:
        self.qualified_profiles = qualified_profiles

    def is_qualified(self, sandbox_profile_id: str) -> bool:
        return sandbox_profile_id in self.qualified_profiles

    def launch(self, argv, *, cwd, worktree_context, environment, sandbox_profile_id):
        if not self.is_qualified(sandbox_profile_id):
            raise RuntimeError("test sandbox profile not qualified")
        return subprocess.Popen(
            list(argv),
            cwd=cwd,
            env=dict(environment),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            close_fds=True,
            start_new_session=True,
            bufsize=0,
        )


def make_request(root: Path, *, objective: str = "run test", write_enabled: bool = False,
                 requires_approval: bool = False, authorization=None, wall_time: int = 5) -> StartRequest:
    return StartRequest(
        request_id="request-1",
        plan_id="plan-1",
        task_ref="Joka-kun/mcp-lab#156",
        run_id="run-1",
        attempt_id="attempt-1",
        worktree=WorktreeContext(
            workspace_id="workspace-1",
            worktree_id="worktree-1",
            absolute_path=root,
            base_sha=BASE_SHA,
            initial_head_sha=HEAD_SHA,
            allowed_paths=("src/mcp_lab/orchestrator/executors", "tests/test_executor_adapters.py"),
        ),
        task_brief=TaskBrief(
            objective=objective,
            instructions="execute the bounded fixture task",
            acceptance_criteria=("emit a terminal result",),
        ),
        budget=ExecutionBudget(
            wall_time_seconds=wall_time,
            max_stdout_bytes=128 * 1024,
            max_stderr_bytes=16 * 1024,
            max_event_frame_bytes=16 * 1024,
            max_pending_event_bytes=64 * 1024,
        ),
        sandbox_profile_id="test-sandbox",
        plan_digest=PLAN_DIGEST,
        scope_digest=SCOPE_DIGEST,
        write_enabled=write_enabled,
        requires_approval_interaction=requires_approval,
        authorization=authorization,
    )


ELP_CHILD = r'''import datetime, hashlib, json, sys, uuid

def read_frame():
    line = sys.stdin.readline()
    return json.loads(line) if line else None

def send(value):
    sys.stdout.write(json.dumps(value, separators=(",", ":"), sort_keys=True) + "\n")
    sys.stdout.flush()

def event(session_ref, request, seq, kind, payload):
    now = datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
    send({"frame_type": "event", "event": {
        "event_id": str(uuid.uuid4()),
        "session_ref": session_ref,
        "run_id": request["run_id"],
        "attempt_id": request["attempt_id"],
        "sequence": seq,
        "schema_version": 1,
        "occurred_at": now,
        "kind": kind,
        "payload": payload,
    }})

hello = read_frame()
if not hello or hello.get("frame_type") != "hello":
    raise SystemExit(11)
send({"frame_type": "ready", "protocol_version": "elp/1", "nonce": hello["nonce"],
      "features": ["ordered_events", "interrupt", "cancel"]})
first = read_frame()
if not first:
    raise SystemExit(12)
if first.get("frame_type") == "shutdown":
    raise SystemExit(0)
if first.get("frame_type") != "start":
    raise SystemExit(13)
request = first["request"]
session_ref = first["session_ref"]
digest = first["request_digest"]
event(session_ref, request, 1, "session_started", {"protocol_version": "elp/1", "request_digest": digest})
objective = request["task_brief"]["objective"]
if objective == "hang":
    while True:
        control = read_frame()
        if not control:
            break
        if control.get("frame_type") == "cancel":
            event(session_ref, request, 2, "session_cancelled", {
                "operation_id": control["operation_id"], "stopped": True, "exit_code": 0
            })
        elif control.get("frame_type") == "interrupt":
            event(session_ref, request, 2, "session_interrupted", {
                "operation_id": control["operation_id"], "stopped": True, "exit_code": 0
            })
        elif control.get("frame_type") == "shutdown":
            break
else:
    artifacts = []
    result_digest = hashlib.sha256(json.dumps(
        {"exit_code": 0, "artifacts": artifacts},
        ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")).hexdigest()
    event(session_ref, request, 2, "session_completed", {
        "exit_code": 0, "result_digest": result_digest, "artifacts": artifacts
    })
    while True:
        control = read_frame()
        if not control or control.get("frame_type") == "shutdown":
            break
raise SystemExit(0)
'''


class ExecutorRegistryTests(unittest.TestCase):
    def test_exact_version_registry_accepts_independent_adapters(self):
        registry = ExecutorRegistry()
        first = FakeExecutorAdapter(adapter_id="fake-a")
        second = FakeExecutorAdapter(adapter_id="fake-b")
        registry.register(first)
        registry.register(second)
        self.assertIs(registry.resolve("fake-a", "1.0.0"), first)
        self.assertIs(registry.resolve("fake-b", "1.0.0"), second)
        self.assertEqual(len(registry.descriptors()), 2)

    def test_registry_rejects_duplicate_id_and_version(self):
        registry = ExecutorRegistry()
        registry.register(FakeExecutorAdapter())
        with self.assertRaises(ValueError):
            registry.register(FakeExecutorAdapter())

    def test_registry_requires_exact_version_and_capability(self):
        registry = ExecutorRegistry()
        registry.register(FakeExecutorAdapter())
        with self.assertRaises(LookupError):
            registry.resolve("fake", "2.0.0")
        with self.assertRaises(UnsupportedCapability):
            registry.resolve("fake", "1.0.0", required_capabilities={Capability.APPROVAL_INTERACTION})


class FakeExecutorAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        self.adapter = FakeExecutorAdapter()

    def tearDown(self):
        self.temporary.cleanup()

    def test_start_is_idempotent_and_changed_digest_conflicts(self):
        request = make_request(self.root)
        handle = self.adapter.start(request, "run-1:attempt-1:start")
        self.assertEqual(handle, self.adapter.start(request, "run-1:attempt-1:start"))
        changed = make_request(self.root, objective="different objective")
        with self.assertRaises(IdempotencyConflict):
            self.adapter.start(changed, "run-1:attempt-1:start")
        resolution = self.adapter.reconcile_start("run-1:attempt-1:start", start_request_digest(request))
        self.assertEqual(resolution.state, StartResolutionState.FOUND)
        self.assertEqual(resolution.handle, handle)

    def test_event_replay_and_cursor_ack_are_at_least_once(self):
        handle = self.adapter.start(make_request(self.root), "key")
        first = self.adapter.events(handle, 0).events[0]
        replay = self.adapter.events(handle, 0).events[0]
        self.assertEqual(first.event_id, replay.event_id)
        self.adapter.complete(handle)
        page = self.adapter.events(handle, 1)
        self.assertEqual([item.sequence for item in page.events], [2])
        with self.assertRaises(EventCursorExpired):
            self.adapter.events(handle, 0)

    def test_collect_result_is_unavailable_until_terminal_and_then_idempotent(self):
        handle = self.adapter.start(make_request(self.root), "key")
        with self.assertRaises(ResultUnavailable):
            self.adapter.collect_result(handle)
        result = self.adapter.complete(handle)
        self.assertEqual(result.outcome, ExecutorOutcome.SUCCEEDED)
        self.assertIs(self.adapter.collect_result(handle), result)
        self.assertEqual(self.adapter.inspect(handle).state, SessionState.SUCCEEDED)

    def test_cancel_is_terminal_and_idempotent(self):
        handle = self.adapter.start(make_request(self.root), "key")
        first = self.adapter.cancel(handle, "cancel-1")
        second = self.adapter.cancel(handle, "cancel-1")
        self.assertEqual(first, second)
        self.assertTrue(first.stopped)
        self.assertEqual(self.adapter.collect_result(handle).outcome, ExecutorOutcome.CANCELLED)

    def test_artifact_digest_is_canonical_and_paths_are_worktree_relative(self):
        handle = self.adapter.start(make_request(self.root), "artifact-key")
        artifact = ArtifactRef("artifacts/result.json", "a" * 64, 12, "application/json")
        result = self.adapter.complete(handle, (artifact,))
        self.assertEqual(result.artifacts, (artifact,))
        with self.assertRaises(ValueError):
            ArtifactRef("../outside.txt", "b" * 64, 1, "text/plain")

    def test_diagnostic_text_is_redacted_before_event_storage(self):
        handle = self.adapter.start(make_request(self.root), "redaction-key")
        event = self.adapter.emit_event(handle, EventKind.DIAGNOSTIC, {
            "code": "child_warning", "severity": "warning", "message": "token=secret-value"
        })
        self.assertEqual(event.payload["message"], "token=[REDACTED]")

    def test_approval_is_broker_outcome_only_and_requires_capability(self):
        adapter = FakeExecutorAdapter(supports_approval_interaction=True)
        authorization = HostExecutionAuthorization(
            authorization_ref="host-auth-ref",
            run_id="run-1",
            attempt_id="attempt-1",
            plan_digest=PLAN_DIGEST,
            scope_digest=SCOPE_DIGEST,
            worktree_id="worktree-1",
            base_sha=BASE_SHA,
            executable_config_digest="e" * 64,
            sandbox_profile_id="test-sandbox",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
        request = make_request(self.root, write_enabled=True, requires_approval=True, authorization=authorization)
        handle = adapter.start(request, "key")
        adapter.request_approval(
            handle,
            approval_request_id="approval-1",
            action="issue.create",
            target="repo#156",
            canonical_args_digest="f" * 64,
            risk_tier="R2",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=1),
            explanation="operator action required",
        )
        receipt = adapter.respond_to_approval(handle, ApprovalResponse("approval-1", "approved", "effect-ref"))
        self.assertTrue(receipt.acknowledged)
        self.assertEqual(adapter.inspect(handle).state, SessionState.RUNNING)
        adapter.complete(handle)

    def test_approval_capability_is_not_inflated(self):
        request = make_request(self.root, write_enabled=True, requires_approval=True)
        with self.assertRaises(UnsupportedCapability):
            self.adapter.start(request, "key")

    def test_durable_resume_is_explicit_and_not_claimed_by_default(self):
        handle = self.adapter.start(make_request(self.root), "key")
        with self.assertRaises(UnsupportedCapability):
            self.adapter.resume(handle)
        resumed = FakeExecutorAdapter(supports_durable_resume=True)
        handle2 = resumed.start(make_request(self.root), "key2")
        self.assertEqual(resumed.resume(handle2).state, SessionState.RUNNING)


class CliExecutorAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        self.config = CliAdapterConfig(
            executable=Path(sys.executable).resolve(),
            argv_prefix=("-I", "-S", "-c", ELP_CHILD),
            environment={"PYTHONIOENCODING": "utf-8"},
            preflight_cwd=self.root,
            qualified_sandbox_profile_ids=frozenset({"test-sandbox"}),
            max_parallel_sessions=2,
            handshake_timeout_seconds=2,
            start_ack_timeout_seconds=2,
            operation_timeout_seconds=1,
            termination_grace_seconds=0.2,
            max_frame_bytes=65536,
            max_stdout_bytes=128 * 1024,
            max_stderr_bytes=16 * 1024,
        )
        self.adapter = CliExecutorAdapter(self.config, process_launcher=DirectTestLauncher())

    def tearDown(self):
        self.temporary.cleanup()

    def wait_result(self, handle, timeout=3):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                return self.adapter.collect_result(handle)
            except ResultUnavailable:
                time.sleep(0.02)
        self.fail("executor result did not become available")

    def test_health_and_preflight_negotiate_only_child_supported_capabilities(self):
        health = self.adapter.health()
        self.assertTrue(health.healthy, health.diagnostic)
        self.assertEqual(health.protocol_version, "elp/1")
        self.assertNotIn(Capability.APPROVAL_INTERACTION, health.negotiated_capabilities)
        report = self.adapter.preflight(None, frozenset(), "test-sandbox")
        self.assertTrue(report.ready, report.diagnostic)
        self.assertFalse(self.adapter.preflight(None, frozenset({Capability.APPROVAL_INTERACTION}), "test-sandbox").ready)

    def test_no_direct_unsandboxed_fallback(self):
        adapter = CliExecutorAdapter(self.config, process_launcher=None)
        self.assertFalse(adapter.preflight(None, frozenset(), "test-sandbox").ready)
        with self.assertRaises(Exception):
            adapter.start(make_request(self.root), "key")

    def test_cli_session_success_validates_terminal_event_and_process_exit(self):
        handle = self.adapter.start(make_request(self.root), "run-1:attempt-1:start")
        result = self.wait_result(handle)
        self.assertEqual(result.outcome, ExecutorOutcome.SUCCEEDED)
        self.assertEqual(result.exit_code, 0)
        events = self.adapter.events(handle, 0)
        self.assertEqual([item.kind for item in events.events], [EventKind.SESSION_STARTED, EventKind.SESSION_COMPLETED])
        self.assertEqual(self.adapter.collect_result(handle), result)

    def test_cli_cancel_sends_control_and_requires_stopped_terminal_event(self):
        handle = self.adapter.start(make_request(self.root, objective="hang"), "cancel-key")
        receipt = self.adapter.cancel(handle, "cancel-op-1")
        self.assertTrue(receipt.stopped)
        result = self.wait_result(handle)
        self.assertEqual(result.outcome, ExecutorOutcome.CANCELLED)
        self.assertEqual(self.adapter.inspect(handle).state, SessionState.CANCELLED)

    def test_cli_timeout_kills_and_reaps_process_group(self):
        handle = self.adapter.start(make_request(self.root, objective="hang", wall_time=1), "timeout-key")
        result = self.wait_result(handle, timeout=3)
        self.assertEqual(result.outcome, ExecutorOutcome.TIMED_OUT)
        self.assertEqual(self.adapter.inspect(handle).state, SessionState.TIMED_OUT)

    def test_write_enabled_start_requires_matching_host_authorization(self):
        request = make_request(self.root, write_enabled=True)
        with self.assertRaises(Exception):
            self.adapter.start(request, "no-auth")

        authorization = HostExecutionAuthorization(
            authorization_ref="auth-ref",
            run_id="run-1",
            attempt_id="attempt-1",
            plan_digest=PLAN_DIGEST,
            scope_digest=SCOPE_DIGEST,
            worktree_id="worktree-1",
            base_sha=BASE_SHA,
            executable_config_digest=self.config.configuration_digest,
            sandbox_profile_id="test-sandbox",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=1),
        )
        authorized = make_request(self.root, write_enabled=True, authorization=authorization)
        handle = self.adapter.start(authorized, "auth-key")
        self.assertEqual(self.wait_result(handle).outcome, ExecutorOutcome.SUCCEEDED)

    def test_sensitive_environment_variables_are_rejected(self):
        with self.assertRaises(Exception):
            CliAdapterConfig(
                executable=Path(sys.executable).resolve(),
                argv_prefix=("-I", "-S", "-c", "pass"),
                environment={"GITHUB_TOKEN": "not-allowed"},
            )

    def test_start_idempotency_reuses_handle_and_rejects_changed_digest(self):
        request = make_request(self.root)
        handle = self.adapter.start(request, "same-key")
        self.assertEqual(self.adapter.start(request, "same-key"), handle)
        changed = make_request(self.root, objective="changed")
        with self.assertRaises(IdempotencyConflict):
            self.adapter.start(changed, "same-key")
        self.assertEqual(
            self.adapter.reconcile_start("same-key", start_request_digest(request)).state,
            StartResolutionState.FOUND,
        )
        self.wait_result(handle)

APPROVAL_CHILD = r'''import datetime, hashlib, json, sys, uuid

def read_frame():
    line = sys.stdin.readline()
    return json.loads(line) if line else None

def send(value):
    sys.stdout.write(json.dumps(value, separators=(",", ":"), sort_keys=True) + "\n")
    sys.stdout.flush()

def event(session_ref, request, seq, kind, payload):
    now = datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
    send({"frame_type": "event", "event": {
        "event_id": str(uuid.uuid4()), "session_ref": session_ref,
        "run_id": request["run_id"], "attempt_id": request["attempt_id"],
        "sequence": seq, "schema_version": 1, "occurred_at": now,
        "kind": kind, "payload": payload,
    }})

hello = read_frame()
send({"frame_type": "ready", "protocol_version": "elp/1", "nonce": hello["nonce"],
      "features": ["ordered_events", "interrupt", "cancel", "approval_interaction"]})
start = read_frame()
if start.get("frame_type") == "shutdown":
    raise SystemExit(0)
request = start["request"]
if "authorization" in request or "authorization_ref" in json.dumps(request):
    raise SystemExit(21)
session_ref = start["session_ref"]
event(session_ref, request, 1, "session_started", {"protocol_version": "elp/1", "request_digest": start["request_digest"]})
event(session_ref, request, 2, "approval_required", {
    "approval_request_id": "approval-1", "action": "issue.create", "target": "repo#156",
    "canonical_args_digest": "f" * 64, "risk_tier": "R2",
    "expires_at": (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=30)).isoformat().replace("+00:00", "Z"),
    "explanation": "operator approval required",
})
control = read_frame()
if not control or control.get("frame_type") != "approval_response":
    raise SystemExit(22)
event(session_ref, request, 3, "approval_resolved", {
    "approval_request_id": control["approval_request_id"],
    "decision": control["decision"],
    "operation_result_ref": control.get("operation_result_ref"),
})
artifacts = []
result_digest = hashlib.sha256(json.dumps(
    {"exit_code": 0, "artifacts": artifacts}, ensure_ascii=False,
    sort_keys=True, separators=(",", ":")
).encode("utf-8")).hexdigest()
event(session_ref, request, 4, "session_completed", {
    "exit_code": 0, "result_digest": result_digest, "artifacts": artifacts
})
while True:
    control = read_frame()
    if not control or control.get("frame_type") == "shutdown":
        break
'''


class CliAdvancedContractTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        self.config = CliAdapterConfig(
            executable=Path(sys.executable).resolve(),
            argv_prefix=("-I", "-S", "-c", ELP_CHILD),
            environment={"PYTHONIOENCODING": "utf-8"},
            preflight_cwd=self.root,
            qualified_sandbox_profile_ids=frozenset({"test-sandbox"}),
            max_parallel_sessions=2,
            handshake_timeout_seconds=2,
            start_ack_timeout_seconds=2,
            operation_timeout_seconds=0.4,
            termination_grace_seconds=0.2,
            max_frame_bytes=65536,
            max_stdout_bytes=128 * 1024,
            max_stderr_bytes=16 * 1024,
        )

    def tearDown(self):
        self.temporary.cleanup()

    def adapter_for(self, script, *, optional=(), operation_timeout=None, start_ack_timeout=None):
        config = replace(
            self.config,
            argv_prefix=("-I", "-S", "-c", script),
            declared_optional_capabilities=frozenset(optional),
            operation_timeout_seconds=operation_timeout or self.config.operation_timeout_seconds,
            start_ack_timeout_seconds=start_ack_timeout or self.config.start_ack_timeout_seconds,
        )
        return CliExecutorAdapter(config, process_launcher=DirectTestLauncher())

    def wait_result(self, adapter, handle, timeout=3):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                return adapter.collect_result(handle)
            except ResultUnavailable:
                time.sleep(0.02)
        self.fail("executor result did not become available")

    def wait_state(self, adapter, handle, state, timeout=2):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if adapter.inspect(handle).state is state:
                return
            time.sleep(0.01)
        self.fail(f"executor did not enter {state}")

    def test_bad_nonce_is_not_started_and_safe_to_retry(self):
        script = ELP_CHILD.replace('"nonce": hello["nonce"]', '"nonce": "wrong-nonce"')
        adapter = self.adapter_for(script)
        request = make_request(self.root)
        key = make_start_idempotency_key("cli", "run-1", "attempt-1", "nonce-case")
        with self.assertRaises(Exception):
            adapter.start(request, key)
        self.assertEqual(adapter.reconcile_start(key, start_request_digest(request)).state, StartResolutionState.NOT_STARTED)

    def test_missing_required_child_feature_fails_health_and_preflight(self):
        script = ELP_CHILD.replace(
            '["ordered_events", "interrupt", "cancel"]', '["ordered_events"]'
        )
        adapter = self.adapter_for(script)
        self.assertFalse(adapter.health().healthy)
        self.assertFalse(adapter.preflight(None, frozenset(), "test-sandbox").ready)

    def test_missing_terminal_event_fails_closed(self):
        script = ELP_CHILD.replace('else:\n    artifacts = []', 'else:\n    raise SystemExit(0)\n    artifacts = []')
        adapter = self.adapter_for(script)
        handle = adapter.start(make_request(self.root), "missing-terminal")
        result = self.wait_result(adapter, handle)
        self.assertEqual(result.outcome, ExecutorOutcome.FAILED)
        self.assertEqual(result.error.code, "missing_terminal_event")
        self.assertEqual(adapter.events(handle, 0).events[-1].kind, EventKind.SESSION_FAILED)

    def test_stdout_prose_is_rejected_as_protocol_violation(self):
        script = ELP_CHILD.replace(
            'objective = request["task_brief"]["objective"]',
            'sys.stdout.write("plain text\\n"); sys.stdout.flush()\nobjective = request["task_brief"]["objective"]',
        )
        adapter = self.adapter_for(script)
        handle = adapter.start(make_request(self.root), "stdout-prose")
        result = self.wait_result(adapter, handle)
        self.assertEqual(result.outcome, ExecutorOutcome.FAILED)
        self.assertIn(result.error.code, {"protocol_violation", "missing_terminal_event"})

    def test_event_after_terminal_is_rejected(self):
        script = ELP_CHILD.replace(
            '    while True:\n        control = read_frame()\n        if not control or control.get("frame_type") == "shutdown":\n            break\nraise SystemExit(0)',
            '    event(session_ref, request, 3, "progress", {"message": "late event"})\n    while True:\n        control = read_frame()\n        if not control or control.get("frame_type") == "shutdown":\n            break\nraise SystemExit(0)',
        )
        adapter = self.adapter_for(script)
        handle = adapter.start(make_request(self.root), "late-event")
        result = self.wait_result(adapter, handle)
        self.assertEqual(result.outcome, ExecutorOutcome.FAILED)
        self.assertEqual(result.error.code, "protocol_violation")

    def test_terminal_event_is_held_until_process_group_reap(self):
        script = ELP_CHILD.replace(
            'import datetime, hashlib, json, sys, uuid',
            'import datetime, hashlib, json, sys, uuid, time',
        ).replace(
            '    while True:\n        control = read_frame()\n        if not control or control.get("frame_type") == "shutdown":\n            break\nraise SystemExit(0)',
            '    time.sleep(2)\n    while True:\n        control = read_frame()\n        if not control or control.get("frame_type") == "shutdown":\n            break\nraise SystemExit(0)',
        )
        adapter = self.adapter_for(script, operation_timeout=0.2)
        handle = adapter.start(make_request(self.root), "held-terminal")
        time.sleep(0.05)
        self.assertEqual([e.kind for e in adapter.events(handle, 0).events], [EventKind.SESSION_STARTED])
        result = self.wait_result(adapter, handle)
        self.assertEqual(result.outcome, ExecutorOutcome.FAILED)
        self.assertEqual(adapter.events(handle, 1).events[-1].kind, EventKind.SESSION_COMPLETED)

    def test_unknown_start_ack_is_not_retried_as_not_started(self):
        script = r'''import json, sys, time
hello = json.loads(sys.stdin.readline())
sys.stdout.write(json.dumps({"frame_type":"ready","protocol_version":"elp/1","nonce":hello["nonce"],"features":["ordered_events","interrupt","cancel"]}) + "\n")
sys.stdout.flush()
start = json.loads(sys.stdin.readline())
if start.get("frame_type") == "start":
    time.sleep(5)
'''
        adapter = self.adapter_for(script, start_ack_timeout=0.25)
        request = make_request(self.root)
        key = make_start_idempotency_key("cli", "run-1", "attempt-1", "no-ack")
        with self.assertRaises(Exception):
            adapter.start(request, key)
        self.assertEqual(adapter.reconcile_start(key, start_request_digest(request)).state, StartResolutionState.UNKNOWN)

    def test_approval_is_broker_mediated_and_authorization_is_not_sent_to_child(self):
        adapter = self.adapter_for(APPROVAL_CHILD, optional={Capability.APPROVAL_INTERACTION})
        authorization = HostExecutionAuthorization(
            authorization_ref="host-auth-ref", run_id="run-1", attempt_id="attempt-1",
            plan_digest=PLAN_DIGEST, scope_digest=SCOPE_DIGEST, worktree_id="worktree-1",
            base_sha=BASE_SHA, executable_config_digest=adapter.config.configuration_digest,
            sandbox_profile_id="test-sandbox", expires_at=datetime.now(timezone.utc) + timedelta(minutes=1),
        )
        request = make_request(self.root, objective="approval", write_enabled=True,
                               requires_approval=True, authorization=authorization)
        handle = adapter.start(request, "approval")
        self.wait_state(adapter, handle, SessionState.WAITING_APPROVAL)
        receipt = adapter.respond_to_approval(handle, ApprovalResponse("approval-1", "approved", "effect-ref"))
        self.assertTrue(receipt.acknowledged)
        self.assertEqual(self.wait_result(adapter, handle).outcome, ExecutorOutcome.SUCCEEDED)
        kinds = [event.kind for event in adapter.events(handle, 0).events]
        self.assertEqual(kinds, [EventKind.SESSION_STARTED, EventKind.APPROVAL_REQUIRED,
                                 EventKind.APPROVAL_RESOLVED, EventKind.SESSION_COMPLETED])

    def test_child_cannot_self_approve_without_host_broker_response(self):
        script = APPROVAL_CHILD.replace(
            'control = read_frame()\nif not control or control.get("frame_type") != "approval_response":\n    raise SystemExit(22)',
            'control = {"frame_type": "approval_response", "approval_request_id": "approval-1", "decision": "approved", "operation_result_ref": "effect-ref"}',
        )
        adapter = self.adapter_for(script, optional={Capability.APPROVAL_INTERACTION})
        handle = adapter.start(make_request(self.root), "self-approval")
        result = self.wait_result(adapter, handle)
        self.assertEqual(result.outcome, ExecutorOutcome.FAILED)
        self.assertEqual(result.error.code, "protocol_violation")

    def test_interrupt_acknowledgement_is_explicit(self):
        adapter = self.adapter_for(ELP_CHILD)
        handle = adapter.start(make_request(self.root, objective="hang"), "interrupt")
        receipt = adapter.interrupt(handle, "interrupt-op")
        self.assertTrue(receipt.acknowledged)
        self.assertTrue(receipt.stopped)
        self.assertEqual(self.wait_result(adapter, handle).outcome, ExecutorOutcome.INTERRUPTED)

    def test_host_reaps_descendants_after_cancel(self):
        script = ELP_CHILD.replace(
            'import datetime, hashlib, json, sys, uuid',
            'import datetime, hashlib, json, sys, uuid, subprocess, os',
        ).replace(
            'objective = request["task_brief"]["objective"]',
            '''objective = request["task_brief"]["objective"]
if objective == "hang-descendant":
    marker = os.path.join(request["worktree"]["absolute_path"], "orphan-marker")
    child_code = "import time; time.sleep(1.0); open(" + repr(marker) + ", 'w').write('alive')"
    subprocess.Popen([sys.executable, "-I", "-S", "-c", child_code], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    objective = "hang"''',
        )
        adapter = self.adapter_for(script)
        handle = adapter.start(make_request(self.root, objective="hang-descendant"), "descendant")
        self.assertTrue(adapter.cancel(handle, "cancel-descendant").stopped)
        self.wait_result(adapter, handle)
        time.sleep(1.1)
        self.assertFalse((self.root / "orphan-marker").exists())

    def test_cli_event_cursor_replay_and_acknowledgement(self):
        adapter = self.adapter_for(ELP_CHILD)
        handle = adapter.start(make_request(self.root), "cursor")
        self.wait_result(adapter, handle)
        first = adapter.events(handle, 0)
        replay = adapter.events(handle, 0)
        self.assertEqual(first.events[0].event_id, replay.events[0].event_id)
        adapter.events(handle, first.next_sequence)
        with self.assertRaises(Exception):
            adapter.events(handle, 0)


if __name__ == "__main__":
    unittest.main()
