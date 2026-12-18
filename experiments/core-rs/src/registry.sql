-- Fresh schema from the last v12 writer before 2b8397ac9. Never apply to an existing registry.

CREATE TABLE workspaces (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL UNIQUE,
    root_path TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);

CREATE TABLE projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    workspace_id TEXT UNIQUE REFERENCES workspaces(id),
    repository TEXT UNIQUE,
    remote TEXT,
    CHECK (workspace_id IS NOT NULL OR repository IS NOT NULL),
    CHECK ((remote IS NOT NULL) = (workspace_id IS NOT NULL AND repository IS NOT NULL))
);

CREATE TABLE workflow_runs (
    id TEXT PRIMARY KEY, status TEXT NOT NULL, attempt_id TEXT, payload TEXT NOT NULL
);

CREATE TABLE workflow_events (
    sequence INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES workflow_runs(id),
    status TEXT NOT NULL, attempt_id TEXT, recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX workflow_ready ON workflow_runs(status)
    WHERE status IN ('queued', 'running')
    AND json_type(payload, '$.worker_image') = 'text';

CREATE UNIQUE INDEX workflow_request_key ON workflow_runs(
    json_extract(payload, '$.workspace_id'),
    json_extract(payload, '$.request_key')
    ) WHERE json_type(payload, '$.request_key') = 'text';

CREATE TABLE component_activations (
    root_path TEXT NOT NULL,
    component_id TEXT NOT NULL,
    active_version TEXT NOT NULL,
    active_artifact_sha256 TEXT NOT NULL,
    previous_version TEXT,
    previous_artifact_sha256 TEXT,
    activated_at TEXT NOT NULL,
    PRIMARY KEY (root_path, component_id),
    CHECK (length(active_artifact_sha256) = 64),
    CHECK (previous_artifact_sha256 IS NULL OR length(previous_artifact_sha256) = 64)
);

CREATE TABLE infrastructure_targets (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL UNIQUE,
    provider TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    host_key_sha256 TEXT,
    credential_ref TEXT,
    privilege_level TEXT NOT NULL DEFAULT 'unknown'
    CHECK (privilege_level IN ('unknown', 'rootless', 'host-admin-equivalent')),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    capabilities_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL, allowed_operations_json TEXT NOT NULL DEFAULT '[]', rootful_accepted INTEGER NOT NULL DEFAULT 0
    CHECK (rootful_accepted IN (0, 1)),
    CHECK (host_key_sha256 IS NULL OR length(host_key_sha256) = 64)
);

CREATE TABLE infrastructure_plans (
    id TEXT PRIMARY KEY,
    target_id TEXT NOT NULL REFERENCES infrastructure_targets(id),
    operation_id TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    arguments_sha256 TEXT NOT NULL CHECK (length(arguments_sha256) = 64),
    risk TEXT NOT NULL CHECK (risk IN ('read-only', 'change', 'destructive', 'critical')),
    status TEXT NOT NULL CHECK (status IN ('planned', 'confirmed', 'running', 'completed', 'failed', 'cancelled', 'interrupted', 'expired')),
    confirmation_sha256 TEXT,
    idempotency_key TEXT NOT NULL,
    recovery_json TEXT,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL, resource_key TEXT NOT NULL DEFAULT '*',
    UNIQUE (target_id, idempotency_key),
    CHECK (confirmation_sha256 IS NULL OR length(confirmation_sha256) = 64)
);

CREATE TABLE infrastructure_runs (
    id TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL REFERENCES infrastructure_plans(id),
    attempt INTEGER NOT NULL CHECK (attempt > 0),
    status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'failed', 'cancelled', 'interrupted', 'reconciled')),
    started_at TEXT NOT NULL,
    completed_at TEXT,
    result_json TEXT,
    error_code TEXT,
    UNIQUE (plan_id, attempt)
);

CREATE TABLE infrastructure_leases (
    target_id TEXT NOT NULL REFERENCES infrastructure_targets(id),
    resource_key TEXT NOT NULL,
    run_id TEXT NOT NULL REFERENCES infrastructure_runs(id),
    expires_at TEXT NOT NULL,
    PRIMARY KEY (target_id, resource_key)
);

CREATE TABLE infrastructure_events (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id TEXT NOT NULL REFERENCES infrastructure_plans(id),
    run_id TEXT REFERENCES infrastructure_runs(id),
    actor TEXT NOT NULL,
    channel TEXT NOT NULL,
    event_type TEXT NOT NULL,
    details_json TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);

CREATE INDEX infrastructure_plans_target_status ON infrastructure_plans(target_id, status, expires_at);

CREATE INDEX infrastructure_runs_plan ON infrastructure_runs(plan_id, attempt);

CREATE INDEX infrastructure_events_plan ON infrastructure_events(plan_id, sequence);

CREATE TRIGGER infrastructure_events_no_update
    BEFORE UPDATE ON infrastructure_events
    BEGIN SELECT RAISE(ABORT, 'infrastructure audit events are append-only'); END;

CREATE TRIGGER infrastructure_events_no_delete
    BEFORE DELETE ON infrastructure_events
    BEGIN SELECT RAISE(ABORT, 'infrastructure audit events are append-only'); END;

CREATE TABLE compose_projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL UNIQUE,
    root_path TEXT NOT NULL,
    files_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE workspace_bindings (
    workspace_id TEXT PRIMARY KEY REFERENCES workspaces(id) ON DELETE CASCADE,
    git_anchor TEXT,
    private_specs INTEGER NOT NULL DEFAULT 0 CHECK (private_specs IN (0, 1))
);

CREATE INDEX workflow_runs_workspace ON workflow_runs(
    json_extract(payload, '$.workspace_id')
    ) WHERE json_extract(payload, '$.workspace_id') IS NOT NULL;

CREATE INDEX workflow_events_run ON workflow_events(run_id, sequence);

CREATE INDEX workflow_events_verified_run ON workflow_events(run_id) WHERE status='verified';

PRAGMA user_version = 12;
