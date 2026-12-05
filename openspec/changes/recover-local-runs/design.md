# Local recovery design

Keep one coordinator and the legacy per-run lock for local review and delivery. Serialize run state and journal events in SQLite. Use attempt IDs to fence result acceptance. Keep artifacts on disk. Import legacy records on first access under a transaction. The optional local worker loop picks ready runs and retries interrupted work. An explicitly configured Docker image executes commands in an offline disposable container using only an isolated checkout and staged inputs.

Index workspace request keys and pending Docker runs in SQLite so queue and submission lookups use indexes as completed history grows. The migration changes indexes without rewriting run payloads or artifact paths.

Docker workers keep their writable checkout and Git index in tmpfs. Existing Git objects are read through a Git alternate on the read-only staged checkout, avoiding a second copy of the object database.

## Consistent backup boundary

Base revision: 6f533eaa.

A consistent snapshot needs one maintenance barrier across workspace and project registration, workflow submission, attempt execution, review, delivery and Beads outcome publication. The barrier must cover complete operations, including artifact writes before and after SQLite commits. Locking SQLite transactions alone does not freeze files. The MCP workspace registration tool and direct library entry points must acquire the same barrier as CLI entry points. Nested operations need reentrant shared ownership without accidentally releasing another thread's lock. The coordinator must release its shared ownership when idle, so an exclusive backup request can make progress.

A Beads database can also be modified by a separate `bd` process, another checkout or a Dolt remote. A lock implemented only in MCP Lab cannot pause those writers. Backup must use Beads' supported backup mechanism and require the selected Beads store to be quiesced by its operator, or verify a supported consistent snapshot protocol before claiming cross-store consistency. Independent Beads writes during the SQLite snapshot must not be silently presented as atomic.

Backups must be created in a private staging directory outside the source state and selected projects. The published snapshot requires an integrity manifest and atomic finalization. Restore must verify all content before making changes and retain the prior state for rollback. Existing receipts use absolute state and workspace paths, so restore at a different path requires explicit relocation or rejection. Credentials remain outside the snapshot unless explicitly selected.

Qualification must cover normal entry points and direct adapters, concurrent submissions and review, process death at each persistence boundary, a failed Beads backup, corrupted archives and a complete restore on disposable state. It must not depend on network access or an existing Home Lab.


Managed Beads capture (base 249190d3) supports one registered embedded store
with an operator-configured private local destination. The CLI confirms the
destination against native status, syncs it under the exclusive lock and
records the workspace ID and canonical path. Restore checks both before
running Beads. The external writer shutdown and the retained pre-restore
backup remain operator responsibilities.


Attempt inputs (base cf60875f) are staged in numbered attempt directories
before SQLite commits their receipt. Recovery selects input from the last
committed attempt and removes uncommitted staging when reusing the next
number. Verification publishes the candidate file through the SQLite result
receipt, eliminating a second write for the verified patch. Legacy run-level
candidate and result paths remain readable.


Submission cleanup (base d5bb8d58) creates a pending marker before writing
input files. The backup operation uses the copied SQLite database under the
exclusive maintenance barrier to resolve surviving markers. It removes
uncommitted staging before copying workflow artifacts and preserves recorded
runs, legacy receipts and directories from versions without markers. Queue
polling does not walk the filesystem for cleanup.


Review and delivery staging (base 1ec64898) shares a single disposable path
per run outside the retained artifact tree. The run lock serializes reuse and
the exclusive maintenance lock permits backup to remove abandoned staging.
Review logs and durable delivery intents stay in the existing recovery
boundary. Workflow operations load the receipt once, under their run lock.
