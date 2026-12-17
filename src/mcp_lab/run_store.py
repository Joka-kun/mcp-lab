"""Transactional workflow state and transition history."""
from __future__ import annotations

import json
import os
import re
import stat
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from mcp_lab.state import _database, _read_database

RUN_ID = re.compile(r"[0-9a-f]{32}")
SUBMISSION_PREFIX = ".submission-"
_SAVE_LOCK = threading.Lock()
_SAVE_BEGIN_TIMEOUT = 30.0


@contextmanager
def _save_transaction(db) -> Iterator[None]:
    """Serialize local writers after maintenance admission; never replay a write."""
    if not _SAVE_LOCK.acquire(timeout=_SAVE_BEGIN_TIMEOUT):
        raise TimeoutError("timed out waiting for workflow writer")
    try:
        # A separate MCP process can still own the SQLite write lock. The
        # budget starts after serialization so a slow lock wait cannot shrink
        # it to nothing and make BEGIN IMMEDIATE fail spuriously.
        deadline = time.monotonic() + _SAVE_BEGIN_TIMEOUT
        remaining_ms = max(1, int((deadline - time.monotonic()) * 1000))
        db.execute(f"PRAGMA busy_timeout = {remaining_ms}")
        db.execute("BEGIN IMMEDIATE")
        yield
    except BaseException:
        db.rollback()
        raise
    finally:
        _SAVE_LOCK.release()


def _attempt_id(run: dict[str, Any]) -> str | None:
    attempts = run["attempts"]
    return attempts[-1].get("id") if attempts else None


def _legacy_run(directory: Path) -> dict[str, Any]:
    try:
        descriptor = os.open(directory / "run.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, encoding="utf-8") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
                raise ValueError("invalid legacy workflow receipt")
            run = json.load(source)
    except FileNotFoundError as exc:
        raise ValueError("unknown local run") from exc
    except OSError as exc:
        raise ValueError("legacy workflow receipt is unavailable or unsafe") from exc
    if not isinstance(run, dict) or run.get("id") != directory.name:
        raise ValueError("legacy workflow ID does not match its directory")
    attempts = run.get("attempts")
    if not isinstance(run.get("status"), str) or not isinstance(attempts, list) or not all(
        isinstance(attempt, dict) for attempt in attempts
    ):
        raise ValueError("invalid legacy workflow receipt")
    return run


def peek(directory: Path) -> dict[str, Any]:
    """Prefer the SQLite record, or read its legacy receipt without importing it."""
    with _read_database(directory.parent.parent) as db:
        if db is not None:
            row = db.execute("SELECT payload FROM workflow_runs WHERE id = ?", (directory.name,)).fetchone()
            if row is not None:
                return json.loads(row["payload"])
    return _legacy_run(directory)


def load(directory: Path) -> dict[str, Any]:
    with _database() as db:
        row = db.execute("SELECT payload FROM workflow_runs WHERE id = ?", (directory.name,)).fetchone()
        if row is not None:
            return json.loads(row["payload"])
        run = _legacy_run(directory)
        db.execute("BEGIN IMMEDIATE")
        inserted = db.execute(
            "INSERT OR IGNORE INTO workflow_runs VALUES (?, ?, ?, ?)",
            (run["id"], run["status"], _attempt_id(run), json.dumps(run)),
        )
        if inserted.rowcount:
            _event(db, run)
        row = db.execute("SELECT payload FROM workflow_runs WHERE id = ?", (directory.name,)).fetchone()
        db.commit()
        return json.loads(row["payload"])


def _event(db, run: dict[str, Any]) -> None:
    db.execute(
        "INSERT INTO workflow_events(run_id, status, attempt_id) VALUES (?, ?, ?)",
        (run["id"], run["status"], _attempt_id(run)),
    )


def _require_active_workspace(db, run: dict[str, Any]) -> None:
    workspace_id = run.get("workspace_id")
    if run["status"] in {"queued", "running", "awaiting_candidate"}:
        if not isinstance(workspace_id, str) or not workspace_id.strip():
            raise ValueError("active workflow requires a registered workspace ID")
        registered = db.execute(
            "SELECT 1 FROM workspaces WHERE id = ?", (workspace_id,),
        ).fetchone()
        if registered is None:
            raise ValueError("workspace is no longer registered; refusing to save an active workflow")


def save(run: dict[str, Any], *, completing: str | None = None) -> None:
    values = (run["status"], _attempt_id(run), json.dumps(run, sort_keys=True))
    with _database() as db:
        # _database holds the maintenance lock first; keep this mutex limited
        # to save's transaction so lock ordering with maintenance is unchanged.
        with _save_transaction(db):
            _require_active_workspace(db, run)
            if completing is None:
                db.execute(
                    """INSERT INTO workflow_runs(status, attempt_id, payload, id) VALUES (?, ?, ?, ?)
                       ON CONFLICT(id) DO UPDATE SET status=excluded.status,
                         attempt_id=excluded.attempt_id, payload=excluded.payload""",
                    (*values, run["id"]),
                )
            else:
                updated = db.execute(
                    """UPDATE workflow_runs SET status=?, attempt_id=?, payload=?
                       WHERE id=? AND status='running' AND attempt_id=?""",
                    (*values, run["id"], completing),
                )
                if updated.rowcount != 1:
                    recorded = db.execute(
                        "SELECT attempt_id, payload FROM workflow_runs WHERE id=?", (run["id"],),
                    ).fetchone()
                    if (
                        recorded is not None
                        and recorded["attempt_id"] == completing
                        and json.loads(recorded["payload"]) == run
                    ):
                        return
                    raise ValueError("workflow attempt is no longer current")
            _event(db, run)
            db.commit()


def _submission(db, workspace_id: str, request_key: str) -> dict[str, Any] | None:
    row = db.execute(
        """SELECT payload FROM workflow_runs
           WHERE json_extract(payload, '$.workspace_id') = ?
             AND json_extract(payload, '$.request_key') = ?
             AND json_type(payload, '$.request_key') = 'text'""",
        (workspace_id, request_key),
    ).fetchone()
    return json.loads(row["payload"]) if row else None


def find_submission(workspace_id: str, request_key: str) -> dict[str, Any] | None:
    with _database() as db:
        return _submission(db, workspace_id, request_key)


def submitted_keys(workspace_id: str, keys: list[str]) -> set[str]:
    if not keys:
        return set()
    with _database() as db:
        return {
            row["key"] for row in db.execute(
                """SELECT json_extract(payload, '$.request_key') AS key
                   FROM workflow_runs
                   WHERE json_extract(payload, '$.workspace_id') = ?
                     AND json_type(payload, '$.request_key') = 'text'
                     AND json_extract(payload, '$.request_key') IN
                         (SELECT value FROM json_each(?))""",
                (workspace_id, json.dumps(keys)),
            )
        }


def task_run_statuses(workspace_id: str, task_ids: list[str]) -> dict[str, dict[str, str]]:
    """Project existing submissions onto this page of native tasks; no run payloads leave SQLite."""
    if not task_ids:
        return {}
    with _database() as db:
        # Iterate the returned native IDs and use the existing workspace/request-key index.
        return {
            task_id: {"id": run_id, "status": status}
            for task_id, run_id, status in db.execute(
                """SELECT task.value, r.id, r.status
                   FROM json_each(?) task CROSS JOIN workflow_runs r
                   WHERE json_extract(r.payload, '$.workspace_id') = ?
                     AND json_type(r.payload, '$.request_key') = 'text'
                     AND json_extract(r.payload, '$.request_key') = 'beads:' || task.value
                     AND json_extract(r.payload, '$.beads_task') = task.value""",
                (json.dumps(task_ids), workspace_id),
            )
        }


def enqueue_once(run: dict[str, Any]) -> dict[str, Any] | None:
    """Insert a queued run or return the existing receipt for its workspace key."""
    with _database() as db:
        db.execute("BEGIN IMMEDIATE")
        previous = _submission(db, run["workspace_id"], run["request_key"])
        if previous is not None:
            return previous
        _require_active_workspace(db, run)
        db.execute(
            "INSERT INTO workflow_runs VALUES (?, ?, NULL, ?)",
            (run["id"], run["status"], json.dumps(run)),
        )
        _event(db, run)
        db.commit()
        return None


_READY_PAGE_SIZE = 64
_READY_FILTER = """
    status IN ('queued', 'running')
    AND json_type(payload, '$.worker_image') = 'text'
    AND COALESCE(json_extract(payload, '$.dispatch_wait.retry_after'), 0) <= :cutoff
"""
_READY_RANGE = f"rowid > :after AND rowid <= :through AND {_READY_FILTER}"
# One multi-path extract yields a JSON pair, preserving booleans and large
# integers for the same budget validation as a full run. Never retain the
# complete payload (request, patch history, etc.) in a queue page.
_READY_COLUMNS = """rowid, id,
    json_extract(payload, '$.resource_memory_bytes', '$.resource_cpus') AS budgets"""
# Merge two ordered index ranges so LIMIT can stop without sorting the backlog.
_READY_PAGE = f"""
    SELECT {_READY_COLUMNS} FROM workflow_runs WHERE status = 'queued' AND {_READY_RANGE}
    UNION ALL
    SELECT {_READY_COLUMNS} FROM workflow_runs WHERE status = 'running' AND {_READY_RANGE}
    ORDER BY rowid LIMIT :size
"""


def recoverable_runs() -> Iterator[dict[str, Any]]:
    """Page the queue without keeping a SQLite reader open during execution."""
    cutoff = int(time.time())
    after = 0
    through = None
    while through is None or after < through:
        with _database() as db:
            if through is None:
                through = db.execute("SELECT COALESCE(MAX(rowid), 0) FROM workflow_runs").fetchone()[0]
                if not through:
                    return
            page = db.execute(
                _READY_PAGE, {"after": after, "through": through, "cutoff": cutoff, "size": _READY_PAGE_SIZE},
            ).fetchall()
        if not page:
            break
        for row in page:
            memory, cpus = json.loads(row["budgets"])
            yield {"id": row["id"], "resource_memory_bytes": memory, "resource_cpus": cpus}
        after = page[-1]["rowid"]
        if len(page) < _READY_PAGE_SIZE:
            break


def ready_status(run_id: str) -> str | None:
    """Recheck dispatch eligibility before reserving priority for a waiting run."""
    with _database() as db:
        row = db.execute(
            f"SELECT status FROM workflow_runs WHERE id = :id AND {_READY_FILTER}",
            {"id": run_id, "cutoff": int(time.time())},
        ).fetchone()
    return row[0] if row is not None else None


# Keep both queue views on the same definition of a publication receipt.
_DELIVERY_STATUS = """CASE WHEN json_type(payload, '$.delivery') = 'object'
     THEN CASE WHEN json_type(payload, '$.delivery.pull_request') = 'text'
                 OR (json_type(payload, '$.delivery.pull_request') = 'object'
                     AND json_type(payload, '$.delivery.pull_request.url') = 'text')
               THEN 'published' ELSE 'pending' END
     WHEN json_extract(payload, '$.local_publication.status') = 'published'
          AND json_type(payload, '$.local_publication.branch') = 'text'
          AND json_type(payload, '$.local_publication.commit_sha') = 'text'
          AND json_type(payload, '$.local_publication.tree_sha') = 'text'
          AND json_type(payload, '$.local_publication.attempt_id') = 'text'
     THEN 'published' END"""


# The run_id, sequence index can seek to the final event, without walking a run's history.
_LATEST_RUN_EVENT = "SELECT MAX(sequence) FROM workflow_events WHERE run_id=r.id"
# A currently verified legacy row may not have a recorded verification event.
_CANDIDATE_ACTIVITY = """r.status='verified' OR EXISTS (
    SELECT 1 FROM workflow_events v WHERE v.run_id=r.id AND v.status='verified'
)"""


def unfinished_page(
    workspace_id: str, expected_sequence: int | None, offset: int, limit: int,
) -> tuple[int, list[Any]]:
    """Page task runs by last activity. Never project the private checkpoint body."""
    with _database() as db:
        db.execute("BEGIN")
        # Include activity from hidden runs when validating a cursor.
        sequence = db.execute(
            f"""SELECT COALESCE(MAX(({_LATEST_RUN_EVENT})), 0) FROM workflow_runs r
                WHERE json_extract(r.payload,'$.workspace_id')=?""", (workspace_id,),
        ).fetchone()[0]
        if expected_sequence is not None and sequence != expected_sequence:
            raise ValueError("queue changed since the cursor was issued; restart paging")
        rows = db.execute(
            f"""SELECT r.id, r.status, json_extract(payload,'$.base_commit') AS base,
                       json_extract(payload,'$.beads_task') AS task,
                       json_extract(payload,'$.checkpoint.revision') AS revision,
                       json_extract(payload,'$.checkpoint.saved_at') AS saved_at,
                       json_extract(payload,'$.checkpoint.sha256') IS NOT NULL AS has_draft
                FROM workflow_runs r
                JOIN workflow_events e ON e.sequence=({_LATEST_RUN_EVENT})
                WHERE json_extract(payload,'$.workspace_id')=?
                  AND json_type(payload,'$.beads_task')='text'
                  AND json_extract(payload,'$.beads_outcome') IS NULL
                  AND r.status IN ('awaiting_candidate','queued','running','interrupted','failed','verified')
                ORDER BY e.sequence DESC LIMIT ? OFFSET ?""",
            (workspace_id, limit + 1, offset),
        ).fetchall()
        return sequence, rows


def candidate_page(
    workspace_id: str, expected_sequence: int | None, offset: int, limit: int,
) -> tuple[int, list[Any]]:
    """Read metadata only. The event watermark and page share a SQLite snapshot."""
    with _database() as db:
        db.execute("BEGIN")
        # A match in the newest slice is newer than anything outside it.
        # Use the sequence (rowid) range, not a scan of the run_id index for
        # GROUP BY. Deduplicate updates before inspecting each run's history.
        # If the slice misses, seek only the workspace's runs and their events.
        sequence = db.execute(
            f"""WITH recent AS (
                   SELECT run_id, MAX(sequence) AS sequence
                   FROM workflow_events NOT INDEXED
                   WHERE sequence > (SELECT MAX(sequence) - 128 FROM workflow_events)
                   GROUP BY run_id
               ) SELECT COALESCE((
                   SELECT MAX(e.sequence) FROM recent e
                   WHERE (SELECT 1 FROM workflow_runs r
                          WHERE r.id=e.run_id AND json_extract(r.payload, '$.workspace_id')=:workspace
                             AND ({_CANDIDATE_ACTIVITY}))
               ), (
                    SELECT MAX(({_LATEST_RUN_EVENT})) FROM workflow_runs r
                   WHERE json_extract(r.payload, '$.workspace_id')=:workspace
                      AND ({_CANDIDATE_ACTIVITY})
               ), 0)""", {"workspace": workspace_id},
        ).fetchone()[0]
        if expected_sequence is not None and sequence != expected_sequence:
            raise ValueError("queue changed since the cursor was issued; restart paging")
        # Reuse extracted metadata for validation and ranking without repeatedly
        # walking each run payload. Keep request content out of the temporary table.
        rows = db.execute(
            f"""WITH receipts AS MATERIALIZED (
                SELECT id, json_extract(payload,'$.base_commit') AS base,
                       json_extract(payload,'$.attempts[#-1].verified_tree') AS tree,
                       json_extract(payload,'$.review.verified_tree') AS reviewed,
                       json_extract(payload,'$.review.decision') AS verdict,
                       CASE WHEN {_DELIVERY_STATUS} = 'published' THEN 1 ELSE 0 END AS published
                FROM workflow_runs
                WHERE status='verified' AND json_extract(payload,'$.workspace_id')=?
            ), scoped AS (
                SELECT id, base, tree, published,
                       CASE WHEN verdict IN ('approved','changes_requested','rejected')
                            THEN verdict END AS decision,
                       CASE WHEN verdict='approved' AND reviewed IS NOT tree THEN 1 ELSE 0 END AS invalid
                FROM receipts
                WHERE typeof(base)='text' AND length(base) IN (40,64) AND base NOT GLOB '*[^0-9a-f]*'
                  AND typeof(tree)='text' AND length(tree) IN (40,64) AND tree NOT GLOB '*[^0-9a-f]*'
            ), ranked AS (
                SELECT id, base, tree, decision,
                       COUNT(*) OVER g AS copies, SUM(published) OVER g AS publications,
                       MAX(invalid) OVER g AS mismatch,
                       MAX(decision='approved') OVER g AS approved,
                       MAX(decision IN ('changes_requested','rejected')) OVER g AS opposed,
                       ROW_NUMBER() OVER (g ORDER BY (decision='approved') DESC,
                                          invalid, published DESC, id) AS rank
                FROM scoped WINDOW g AS (PARTITION BY base,tree)
            ) SELECT * FROM ranked WHERE rank=1 ORDER BY base,tree LIMIT ? OFFSET ?""",
            (workspace_id, limit + 1, offset),
        ).fetchall()
        return sequence, rows


# Match the Rust queue ledger: ordinary tails stop early, dense tails
# seek distinct run IDs using the existing (run_id, sequence) index.
_RECENT_EVENT_SCAN = 1024
_DISTINCT_RECENT = """WITH RECURSIVE ids(id) AS (
    SELECT MIN(run_id) FROM workflow_events
    UNION ALL
    SELECT (SELECT run_id FROM workflow_events WHERE run_id > ids.id
            ORDER BY run_id LIMIT 1) FROM ids WHERE id IS NOT NULL
) SELECT id FROM ids WHERE id IS NOT NULL
  ORDER BY (SELECT MAX(sequence) FROM workflow_events WHERE run_id=ids.id) DESC
  LIMIT ?"""

def _recent_run_ids(db, limit: int) -> list[str]:
    if limit <= 0:
        return []
    recent: dict[str, None] = {}
    for scanned, (run_id,) in enumerate(
        db.execute("SELECT run_id FROM workflow_events ORDER BY sequence DESC"), 1,
    ):
        recent[run_id] = None
        if len(recent) == limit:
            return list(recent)
        if scanned == _RECENT_EVENT_SCAN:
            recent = dict.fromkeys(run_id for (run_id,) in db.execute(_DISTINCT_RECENT, (limit,)))
            if len(recent) == limit:
                return list(recent)
            break
    # Keep receipts without events visible after those with known activity.
    for (run_id,) in db.execute("SELECT id FROM workflow_runs ORDER BY rowid DESC"):
        recent[run_id] = None
        if len(recent) == limit:
            break
    return list(recent)


def _recent_runs(db, limit: int) -> list[dict[str, Any]]:
    if limit <= 0:
        return []
    ids = _recent_run_ids(db, limit)
    if not ids:
        return []
    rows = db.execute(
        f"""SELECT r.id, status, json_extract(payload, '$.project_id') AS project_id,
                  json_extract(payload, '$.workspace_id') AS workspace_id,
                  json_array_length(payload, '$.attempts') AS attempts,
                  json_extract(payload, '$.beads_task') AS beads_task,
                  json_extract(payload, '$.spec_change') AS spec_change,
                  {_DELIVERY_STATUS} AS delivery_status
           FROM json_each(?) recent CROSS JOIN workflow_runs r ON r.id=recent.value
           ORDER BY recent.key""",
        (json.dumps(ids),),
    )
    return [
        {key: row[key] for key in row.keys()
         if key not in {"beads_task", "spec_change", "delivery_status"} or row[key] is not None}
        for row in rows
    ]


def recent_runs(limit: int) -> list[dict[str, Any]]:
    """List receipts by last activity without reading artifacts or request content."""
    with _database() as db:
        db.execute("BEGIN")
        return _recent_runs(db, limit)


def queue_snapshot(limit: int) -> tuple[dict[str, int], dict[str, int], list[dict[str, Any]]]:
    """Read queue counts and recent receipts from one consistent SQLite snapshot."""
    with _database() as db:
        db.execute("BEGIN")
        counts: dict[str, int] = {}
        failure_counts: dict[str, int] = {}
        # The covering index supplies totals. Only failed runs need JSON reads.
        for status, category, total in db.execute(
            """SELECT status, NULL, COUNT(*) FROM workflow_runs GROUP BY status
               UNION ALL
               SELECT 'failed', CASE
                   WHEN json_extract(payload, '$.error')
                        GLOB 'resource request is impossible:*' THEN 'resource_impossible'
                   WHEN json_extract(payload, '$.error') =
                        'attempt limit reached after interruption' THEN 'interruption_limit'
                   WHEN error =
                        'the task ownership was transferred during verification' THEN 'ownership_lost'
                   WHEN error
                        GLOB 'verification exited with status *'
                        AND json_type(payload, '$.attempts[#-1].check_exit_code') = 'integer'
                        AND json_extract(payload, '$.attempts[#-1].check_exit_code') != 0
                        THEN 'verification_failed'
                   WHEN error LIKE '%pids budget%' THEN 'resource_pids'
                   WHEN error LIKE '%memory budget%' THEN 'resource_memory'
                   WHEN error LIKE '%cpu%budget%' THEN 'resource_cpu'
                   WHEN error GLOB 'resource_impossible:*' THEN 'resource_impossible'
                   WHEN error LIKE 'git apply failed:%corrupt patch%' THEN 'patch_corrupt'
                   WHEN error LIKE 'git apply failed:%patch does not apply%' THEN 'patch_conflict'
                   WHEN error LIKE 'git fetch failed:%dubious ownership%' THEN 'git_ownership'
                   WHEN error LIKE 'input % escapes the execution root%' THEN 'input_scope'
                   WHEN error LIKE '%checkout does not belong to the registered workspace%' THEN 'workspace_mismatch'
                   ELSE 'unknown'
               END AS category, COUNT(*)
               FROM (
                   SELECT payload, json_extract(payload, '$.attempts[#-1].error') AS error
                   FROM workflow_runs WHERE status = 'failed'
               ) GROUP BY category"""
        ):
            if category is None:
                counts[status] = total
            else:
                failure_counts[category] = total
        return counts, failure_counts, _recent_runs(db, limit)
