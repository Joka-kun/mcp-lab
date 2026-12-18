CREATE TABLE workspaces(id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL, root_path TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE projects(id TEXT PRIMARY KEY, name TEXT NOT NULL, workspace_id TEXT NOT NULL, repository TEXT, remote TEXT);
CREATE TABLE workspace_bindings(workspace_id TEXT PRIMARY KEY, private_specs INTEGER NOT NULL DEFAULT 0);
CREATE TABLE workflow_runs(id TEXT PRIMARY KEY, status TEXT NOT NULL, attempt_id TEXT, payload TEXT NOT NULL);
CREATE TABLE workflow_events(sequence INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES workflow_runs(id), status TEXT NOT NULL, attempt_id TEXT, recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
