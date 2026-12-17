from __future__ import annotations

import base64
import hashlib
import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mcp_lab import delivery, git, run_store
from mcp_lab._process import ProcessResult
from tests import HermeticStateMixin


class DeliveryPreviewTests(unittest.TestCase):
    def test_exact_git_output_refuses_truncation(self):
        for result in (
            ProcessResult(0, "M\0a\0", "", stdout_truncated=True),
            ProcessResult(0, "M\0a\0", "", stderr_truncated=True),
        ):
            with self.subTest(result=result), patch(
                "mcp_lab.git.run_bounded_process", return_value=result,
            ), patch("mcp_lab.git.shutil.which", return_value="/usr/bin/git"):
                with self.assertRaisesRegex(ValueError, "incomplete exact output"):
                    git.run_git(Path("/tmp"), Path("/tmp"), "diff", exact_text=True)
            with self.subTest(export=result), patch(
                "mcp_lab.delivery.run_bounded_process", return_value=result,
            ), patch("mcp_lab.delivery.shutil.which", return_value="/usr/bin/git"):
                with self.assertRaisesRegex(ValueError, "incomplete candidate export"):
                    delivery._git_large(Path("/tmp"), Path("/tmp"), "cat-file",
                                        max_output_bytes=100)

    def test_name_status_requires_complete_nul_framing(self):
        self.assertEqual(delivery._parse_name_status_z(""), [])
        self.assertEqual(delivery._parse_name_status_z("M\0a\0"), [
            {"status": "M", "path": "a"},
        ])
        for malformed in ("M\0a", "M\0a\0\0M\0b\0", "M\0a\0\0", "R100\0a\0"):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                delivery._parse_name_status_z(malformed)

    def test_preview_uses_the_bounded_patch_reader_and_reports_exact_tree(self):
        run_id = "a" * 32
        tree = "b" * 40
        run = {
            "status": "verified",
            "workspace_id": "workspace-1",
            "base_commit": "c" * 40,
            "attempts": [{"verified_tree": tree}],
            "review": {
                "decision": "approved",
                "verified_tree": tree,
                "summary": "Independent review approved the candidate.",
            },
        }
        directory = Path("/tmp/mcp-lab-delivery-test")

        @contextmanager
        def locked(_run_id):
            yield directory, run

        @contextmanager
        def scratch(_directory):
            with tempfile.TemporaryDirectory() as temporary:
                yield Path(temporary)

        git_results = iter((
            "M\0value.txt\0",
            "value.txt | 2 + -\n",
            "+after\n",
        ))
        with (
            patch("mcp_lab.delivery._locked_run", locked),
            patch("mcp_lab.delivery._workflow_scratch", scratch),
            patch(
                "mcp_lab.delivery._snapshot",
                return_value=(Path("/tmp/checkout"), Path("/tmp/home"), Path("/tmp/candidate.patch"), tree),
            ),
            patch("mcp_lab.delivery._git", side_effect=lambda *args, **kwargs: next(git_results)),
            patch("mcp_lab.delivery._read_patch", return_value=b"bounded patch bytes") as read_patch,
        ):
            result = delivery.preview_run(run_id)

        read_patch.assert_called_once_with(Path("/tmp/candidate.patch"))
        self.assertEqual(result["verified_tree"], tree)
        self.assertEqual(result["patch_sha256"], hashlib.sha256(b"bounded patch bytes").hexdigest())
        self.assertEqual(result["files"], [{"status": "M", "path": "value.txt"}])
        self.assertEqual(result["diff_preview"], "+after\n")
        self.assertFalse(result["publication_started"])


    def test_paged_preview_reconstructs_approved_patch_and_rejects_stale_pages(self):
        tree = "b" * 40
        run = {
            "status": "verified", "workspace_id": "workspace-1",
            "base_commit": "c" * 40, "attempts": [{"verified_tree": tree}],
            "review": {"decision": "approved", "verified_tree": tree},
        }
        raw = ("+Русский текст 😀\n" * 2500).encode("utf-8")

        @contextmanager
        def locked(_run_id):
            yield Path("/tmp/preview-run"), run

        @contextmanager
        def scratch(_directory):
            yield Path("/tmp/preview-scratch")

        with (
            patch("mcp_lab.delivery._locked_run", locked),
            patch("mcp_lab.delivery._workflow_scratch", scratch),
            patch("mcp_lab.delivery._snapshot", return_value=(
                Path("/tmp/checkout"), Path("/tmp/home"), Path("/tmp/patch"), tree,
            )),
            patch("mcp_lab.delivery._read_patch", return_value=raw) as read_patch,
            patch("mcp_lab.delivery._git") as git,
            patch("mcp_lab.delivery._save") as save,
        ):
            page = delivery.preview_run("a" * 32, page_offset=0)
            digest = page["payload_sha256"]
            chunks = []
            while True:
                self.assertEqual(page["format"], "patch-base64-v1")
                self.assertEqual(page["base_commit"], run["base_commit"])
                self.assertEqual(page["verified_tree"], tree)
                self.assertEqual(page["payload_sha256"], digest)
                self.assertEqual(page["total_bytes"], len(raw))
                self.assertEqual(page["offset"], sum(map(len, chunks)))
                chunk = base64.b64decode(page["data"], validate=True)
                self.assertLessEqual(len(chunk), 8192)
                chunks.append(chunk)
                if page["next_offset"] is None:
                    break
                page = delivery.preview_run(
                    "a" * 32, page_offset=page["next_offset"],
                    expected_payload_sha256=digest,
                )
            self.assertEqual(b"".join(chunks), raw)
            self.assertEqual(digest, hashlib.sha256(raw).hexdigest())
            for kwargs in (
                {"page_offset": 1}, {"page_offset": 8192},
                {"page_offset": 8192, "expected_payload_sha256": "0" * 64},
                {"page_offset": 8192 * 100, "expected_payload_sha256": digest},
            ):
                with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                    delivery.preview_run("a" * 32, **kwargs)
            read_patch.return_value = raw + b"x"
            with self.assertRaisesRegex(ValueError, "payload changed"):
                delivery.preview_run("a" * 32, page_offset=8192,
                                     expected_payload_sha256=digest)
            run["review"]["verified_tree"] = "d" * 40
            with self.assertRaisesRegex(ValueError, "approved review"):
                delivery.preview_run("a" * 32, page_offset=0)
            git.assert_not_called()
            save.assert_not_called()


class DeliveryLocalPublishTests(HermeticStateMixin, unittest.TestCase):
    def test_local_publication_is_attempt_bound_and_receipt_idempotent(self):
        run_id = "a" * 32
        attempt_id = "d" * 32
        workspace_id = "workspace-1"
        base_commit = "c" * 40
        tree = "b" * 40
        commit = "e" * 40
        patch_bytes = b"diff --git a/value.txt b/value.txt\n"
        run = {
            "status": "verified",
            "workspace_id": workspace_id,
            "base_commit": base_commit,
            "beads_attempt": attempt_id,
            "beads_principal": "agent",
            "beads_task": "local-1",
            "attempts": [{"id": attempt_id, "verified_tree": tree}],
            "review": {"decision": "approved", "verified_tree": tree},
        }
        directory = Path("/tmp/mcp-lab-local-publish-test")
        broker_calls = []

        @contextmanager
        def locked(_run_id):
            yield directory, run

        @contextmanager
        def scratch(_directory):
            with tempfile.TemporaryDirectory() as temporary:
                yield Path(temporary)

        class FakeBroker:
            def __init__(self, socket_path, *, timeout):
                self.socket_path = socket_path
                self.timeout = timeout

            def call(self, request):
                broker_calls.append(request)
                return {
                    "status": "created" if len(broker_calls) == 1 else "existing",
                    "workspace_id": workspace_id,
                    "attempt_id": attempt_id,
                    "branch": f"mcp-lab/run-{run_id}-attempt-{attempt_id}",
                    "commit_sha": commit,
                    "base_commit": base_commit,
                    "tree_sha": tree,
                    "worktree_modified": False,
                    "index_modified": False,
                    "conflicts_checked": True,
                }

        with (
            patch("mcp_lab.delivery._locked_run", locked),
            patch("mcp_lab.delivery._workflow_scratch", scratch),
            patch(
                "mcp_lab.delivery._snapshot",
                return_value=(Path("/tmp/checkout"), Path("/tmp/home"), Path("/tmp/candidate.patch"), tree),
            ),
            patch("mcp_lab.delivery._read_patch", return_value=patch_bytes) as read_patch,
            patch("mcp_lab.broker.broker_socket_from_environment", return_value=Path("/run/mcp-lab/broker.sock")),
            patch("mcp_lab.broker.BrokerClient", FakeBroker),
            patch("mcp_lab.beads.owner_of", return_value="agent") as owner,
            patch("mcp_lab.delivery._save") as save,
        ):
            first = delivery.publish_local_run(
                run_id, confirmed=True, require_beads_attempt=attempt_id,
            )
            second = delivery.publish_local_run(
                run_id, confirmed=True, require_beads_attempt=attempt_id,
            )
            for change in (
                {"workspace_id": "other"}, {"status": "pending"}, {"commit_sha": "not-a-sha"},
                {"tree_sha": "c" * 40}, {"conflicts_checked": False}, {"branch": "unrelated"},
            ):
                with self.subTest(change=change), patch.dict(run["local_publication"], change):
                    with self.assertRaisesRegex(ValueError, "different local publication receipt"):
                        delivery.publish_local_run(run_id, confirmed=True, require_beads_attempt=attempt_id)

        self.assertTrue(first["changed"])
        self.assertFalse(second["changed"])
        self.assertEqual(first["local_publication"], second["local_publication"])
        self.assertEqual(first["local_publication"]["status"], "published")
        self.assertEqual(first["local_publication"]["commit_sha"], commit)
        self.assertEqual(len(broker_calls), 2)
        self.assertEqual(broker_calls[0]["operation"], "workspace.git.publish")
        self.assertEqual(broker_calls[0]["attempt_id"], attempt_id)
        self.assertEqual(broker_calls[0]["patch_b64"], base64.b64encode(patch_bytes).decode("ascii"))
        self.assertTrue(broker_calls[0]["confirmed"])
        self.assertEqual(broker_calls[1]["expected_commit"], commit)
        self.assertNotIn("patch_b64", broker_calls[1])
        read_patch.assert_called_once()
        owner.assert_called_once()
        save.assert_called_once()


    def test_publish_local_sends_reviewed_patch_and_persists_broker_receipt(self):
        run_id = "a" * 32
        attempt_id = "b" * 32
        base_commit = "d" * 40
        tree = "c" * 40
        patch_bytes = b"diff --git a/value.txt b/value.txt\n"
        run = {
            "status": "verified",
            "workspace_id": "workspace-1",
            "base_commit": base_commit,
            "beads_attempt": "lease-1",
            "beads_principal": "agent",
            "beads_task": "local-1",
            "attempts": [{"id": attempt_id, "verified_tree": tree}],
            "review": {"decision": "approved", "verified_tree": tree, "summary": "approved"},
        }
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            patch_path = directory / "candidate.patch"
            patch_path.write_bytes(patch_bytes)

            @contextmanager
            def locked(_run_id):
                yield directory, run

            @contextmanager
            def scratch(_directory):
                yield directory

            broker_result = {
                "status": "created",
                "workspace_id": "workspace-1",
                "attempt_id": attempt_id,
                "branch": f"mcp-lab/run-{run_id}-attempt-{attempt_id}",
                "commit_sha": "e" * 40,
                "base_commit": base_commit,
                "tree_sha": tree,
                "worktree_modified": False,
                "index_modified": False,
                "conflicts_checked": True,
            }
            with (
                patch.object(delivery, "_locked_run", locked),
                patch.object(delivery, "_workflow_scratch", scratch),
                patch.object(delivery, "_snapshot", return_value=(directory, directory, patch_path, tree)),
                patch.object(delivery, "_save") as save,
                patch("mcp_lab.broker.broker_socket_from_environment", return_value=Path("/run/mcp-lab/broker.sock")),
                patch("mcp_lab.broker.BrokerClient") as broker_client,
                patch("mcp_lab.beads.owner_of", return_value="agent"),
            ):
                broker_client.return_value.call.return_value = broker_result
                result = delivery.publish_local_run(
                    run_id, require_beads_attempt="lease-1", confirmed=True,
                )

            request = broker_client.return_value.call.call_args.args[0]
            self.assertEqual(request["operation"], "workspace.git.publish")
            self.assertEqual(request["run_id"], run_id)
            self.assertEqual(request["attempt_id"], attempt_id)
            self.assertEqual(request["base_commit"], base_commit)
            self.assertEqual(request["verified_tree"], tree)
            self.assertEqual(request["patch_b64"], base64.b64encode(patch_bytes).decode("ascii"))
            self.assertTrue(request["confirmed"])
            self.assertEqual(result["local_publication"]["branch"], broker_result["branch"])
            self.assertEqual(result["local_publication"]["commit_sha"], broker_result["commit_sha"])
            self.assertFalse(result["local_publication"]["worktree_modified"])
            self.assertFalse(result["local_publication"]["index_modified"])
            self.assertEqual(run["local_publication"], result["local_publication"])
            save.assert_called_once()

    def test_publish_local_rejects_receipt_from_another_attempt_before_broker_call(self):
        run_id = "a" * 32
        attempt_id = "b" * 32
        tree = "c" * 40
        run = {
            "status": "verified",
            "workspace_id": "workspace-1",
            "base_commit": "d" * 40,
            "beads_attempt": attempt_id,
            "attempts": [{"id": attempt_id, "verified_tree": tree}],
            "review": {"decision": "approved", "verified_tree": tree},
            "local_publication": {
                "status": "published",
                "attempt_id": "e" * 32,
                "branch": f"mcp-lab/run-{run_id}-attempt-{'e' * 32}",
            },
        }

        @contextmanager
        def locked(_run_id):
            yield Path("/tmp/mcp-lab-local-publish-test"), run

        with (
            patch("mcp_lab.delivery._locked_run", locked),
            patch("mcp_lab.broker.broker_socket_from_environment", return_value=Path("/run/mcp-lab/broker.sock")),
            patch("mcp_lab.broker.BrokerClient") as broker_client,
            patch("mcp_lab.delivery._workflow_scratch") as scratch,
        ):
            with self.assertRaisesRegex(ValueError, "different attempt"):
                delivery.publish_local_run(
                    run_id, confirmed=True, require_beads_attempt=attempt_id,
                )

        broker_client.assert_not_called()
        scratch.assert_not_called()

    def test_first_publication_rechecks_owner_outcome_and_current_destination(self):
        run = {
            "status": "verified",
            "workspace_id": "workspace-1",
            "base_commit": "d" * 40,
            "beads_attempt": "lease-1",
            "beads_principal": "agent",
            "beads_task": "local-1",
            "attempts": [{"id": "b" * 32, "verified_tree": "c" * 40}],
            "review": {"decision": "approved", "verified_tree": "c" * 40},
        }

        @contextmanager
        def locked(_run_id):
            yield Path("/tmp/mcp-lab-local-publish-test"), run

        with (
            patch.object(delivery, "_locked_run", locked),
            patch.object(delivery, "_workflow_scratch"),
            patch.object(delivery, "_snapshot", return_value=(None, None, None, "c" * 40)),
            patch.object(delivery, "_read_patch", return_value=b"fixture"),
            patch("mcp_lab.broker.broker_socket_from_environment", return_value=Path("broker.sock")),
            patch("mcp_lab.broker.BrokerClient") as broker,
            patch("mcp_lab.beads.owner_of") as owner,
            patch("mcp_lab.projects.projects_for_workspace") as projects,
        ):
            for fields, current_owner, bindings, reason in (
                ({"beads_outcome": {"task_id": "local-1"}}, "agent", [], "finished"),
                ({}, "other-agent", [], "ownership transferred"),
                ({}, None, [], "ownership transferred"),
                ({}, "agent", [SimpleNamespace(repository="owner/project")], "GitHub repository"),
                ({"mcp_workflow": {"destination": ["owner/project", "main"]}}, "agent", [], "GitHub repository"),
                ({"project_id": "missing"}, "agent", [], "project binding"),
            ):
                with self.subTest(reason=reason, fields=fields), patch.dict(run, fields):
                    projects.return_value = bindings
                    owner.return_value = current_owner
                    with self.assertRaisesRegex(ValueError, reason):
                        delivery.publish_local_run("a" * 32, confirmed=True, require_beads_attempt="lease-1")
            broker.assert_not_called()

    def test_publish_local_requires_explicit_confirmation(self):
        with self.assertRaisesRegex(ValueError, "explicit confirmation"):
            delivery.publish_local_run("a" * 32, confirmed=False)



class DeliveryReceiptStatusTests(unittest.TestCase):
    """`recent_runs` must recognise both the legacy string and the unified object PR receipt."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        environment = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(Path(temporary.name) / "state")})
        environment.start()
        self.addCleanup(environment.stop)

    def _status(self, run_id, delivery):
        run_store.save({"id": run_id, "status": "verified", "attempts": [], "delivery": delivery})
        row = next(item for item in run_store.recent_runs(50) if item["id"] == run_id)
        return row.get("delivery_status")

    def test_unified_object_receipt_is_published(self):
        status = self._status("a" * 32, {"pull_request": {
            "url": "https://github.com/Owner/Project/pull/42", "number": 42, "draft": True,
        }})
        self.assertEqual(status, "published")

    def test_legacy_string_receipt_is_published(self):
        status = self._status("b" * 32, {"pull_request": "https://github.com/Owner/Project/pull/7"})
        self.assertEqual(status, "published")

    def test_missing_pull_request_is_not_published(self):
        self.assertNotEqual(self._status("c" * 32, {}), "published")

    def test_invalid_object_receipt_is_not_published(self):
        self.assertNotEqual(self._status("d" * 32, {"pull_request": {"number": 3}}), "published")

    def test_object_receipt_without_url_is_not_published(self):
        self.assertNotEqual(self._status("e" * 32, {"pull_request": {"url": None, "number": 3}}), "published")


class RecordPrFormatTests(unittest.TestCase):
    def _record_external(self, url, run):
        with (
            patch("mcp_lab.delivery._locked_run") as locked,
            patch("mcp_lab.projects.get_project", return_value=SimpleNamespace(
                repository="mixedcase/repo", workspace_id="workspace-1",
            )),
            patch("mcp_lab.delivery._save"),
        ):
            @contextmanager
            def locked_run(_run_id):
                yield Path("/tmp/mcp-lab-record-external"), run

            locked.side_effect = locked_run
            return delivery.record_external_publication(
                "a" * 32,
                repository="MixedCase/Repo",
                base="main",
                base_commit="b" * 40,
                branch=f"mcp-lab/run-{'a' * 12}",
                commit_sha="c" * 40,
                tree_sha="d" * 40,
                pull_request_url=url,
                draft=True,
                confirmed=True,
            )

    def test_record_external_accepts_mixed_case_repo_and_canonicalizes_retry_url(self):
        tree = "d" * 40
        run = {
            "status": "verified", "workspace_id": "workspace-1", "project_id": "project-1",
            "base_commit": "b" * 40,
            "attempts": [{"verified_tree": tree}],
            "review": {"decision": "approved", "verified_tree": tree},
        }
        first = self._record_external("https://github.com/MixedCase/Repo/pull/42", run)
        retry = self._record_external("https://github.com/mIxEdCaSe/rEpO/pull/42", run)
        expected_url = "https://github.com/mixedcase/repo/pull/42"
        self.assertTrue(first["changed"])
        self.assertFalse(retry["changed"])
        self.assertEqual(first["delivery"]["pull_request"]["url"], expected_url)
        self.assertEqual(retry["delivery"], first["delivery"])

    def test_record_external_rejects_wrong_repository_and_malformed_urls(self):
        tree = "d" * 40
        run = {
            "status": "verified", "workspace_id": "workspace-1", "project_id": "project-1",
            "base_commit": "b" * 40,
            "attempts": [{"verified_tree": tree}],
            "review": {"decision": "approved", "verified_tree": tree},
        }
        invalid_urls = (
            "https://github.com/other/repo/pull/42",
            "https://github.com/MixedCase/Repo/pull/0",
            "https://github.com/MixedCase/Repo/pull/42/extra",
            "https://user@github.com/MixedCase/Repo/pull/42",
            "https://github.com/MixedCase/Repo/pull/42?x=1",
            "https://github.com/MixedCase/Repo/pull/42#fragment",
            "https://github.com/MixedCase/Repo/pull/42;extra",
            "https://github.com/MixedCase/Repo/PULL/42",
            "https://github.com/MixedCase/Repo/pull/0042",
            "https://github.com/MixedCase/Repo/pull/42\n",
            "https://github.com/MixedCase/Repo/pull/4²",
            "https://github.com/MixedCase/Repo/pull/4９",
        )
        for url in invalid_urls:
            with self.subTest(url=url), self.assertRaises(ValueError):
                self._record_external(url, run)

    def test_record_pr_persists_the_unified_object_receipt(self):
        run = {"delivery": {"repository": "Owner/Project", "pull_request": None}}
        pr = {"html_url": "https://github.com/Owner/Project/pull/42", "number": 42, "draft": True}
        with patch("mcp_lab.delivery._save") as save:
            delivery._record_pr(Path("/tmp/mcp-lab-record-pr"), run, pr)
        self.assertEqual(run["delivery"]["pull_request"], {
            "url": "https://github.com/Owner/Project/pull/42", "number": 42, "draft": True,
        })
        save.assert_called_once()

    def test_reconcile_is_idempotent_once_the_receipt_is_recorded(self):
        recorded = {"url": "https://github.com/Owner/Project/pull/42", "number": 42, "draft": True}
        run = {"delivery": {"repository": "Owner/Project", "pull_request": recorded}}

        @contextmanager
        def locked(_run_id):
            yield Path("/tmp/mcp-lab-reconcile"), run

        with (
            patch("mcp_lab.delivery._locked_run", locked),
            patch("mcp_lab.delivery._github_cli") as cli,
            patch("mcp_lab.delivery._find_pr") as find,
            patch("mcp_lab.delivery._record_pr") as record,
        ):
            result = delivery.reconcile_run("f" * 32)
        self.assertIs(result, run)
        cli.assert_not_called()
        find.assert_not_called()
        record.assert_not_called()

class DeliveryExportTests(unittest.TestCase):
    def _export(self, name_status, ls_files, batch, **kwargs):
        run_id = "a" * 32
        tree = "b" * 40
        run = {
            "status": "verified",
            "workspace_id": "workspace-1",
            "base_commit": "c" * 40,
            "project_id": "project-1",
            "attempts": [{"verified_tree": tree}],
            "review": {"decision": "approved", "verified_tree": tree, "summary": "ok"},
        }
        directory = Path("/tmp/mcp-lab-delivery-export-test")

        @contextmanager
        def locked(_run_id):
            yield directory, run

        @contextmanager
        def scratch(_directory):
            with tempfile.TemporaryDirectory() as temporary:
                yield Path(temporary)

        project = SimpleNamespace(id="project-1", repository="example/project", workspace_id="workspace-1")
        git_calls: list[tuple] = []

        def fake_git(checkout, home, *args, **kwargs):
            self.assertTrue(kwargs.get("exact_text"))
            git_calls.append(args)
            if "--name-status" in args:
                return name_status
            return ls_files

        large_calls: list[tuple] = []
        def fake_large(checkout, home, *args, max_output_bytes, input=None):
            large_calls.append((args, input))
            return batch

        with (
            patch("mcp_lab.delivery._locked_run", locked),
            patch("mcp_lab.delivery._workflow_scratch", scratch),
            patch("mcp_lab.delivery._snapshot", return_value=(Path("/tmp/checkout"), Path("/tmp/home"), Path("/tmp/candidate.patch"), tree)),
            patch("mcp_lab.delivery._git", side_effect=fake_git),
            patch("mcp_lab.delivery._git_large", side_effect=fake_large),
            patch("mcp_lab.delivery._read_patch", return_value=b"patch"),
            patch("mcp_lab.projects.get_project", return_value=project),
        ):
            result = delivery.export_run(run_id, **kwargs)
        return result, git_calls, large_calls

    def test_parse_cat_file_batch_handles_utf8_empty_and_repeated_blobs(self):
        content = "before" + chr(0x1f642)
        content_bytes = content.encode("utf-8")
        content_sha = hashlib.sha256(
            b"blob " + str(len(content_bytes)).encode("ascii") + b"\0" + content_bytes
        ).hexdigest()
        empty_sha = hashlib.sha256(b"blob 0\0").hexdigest()
        newline = chr(10)
        batch = (
            content_sha + " blob " + str(len(content_bytes)) + newline
            + content + newline
            + empty_sha + " blob 0" + newline + newline
            + content_sha + " blob " + str(len(content_bytes)) + newline
            + content + newline
        )

        self.assertEqual(
            delivery._parse_cat_file_batch(batch, [content_sha, empty_sha, content_sha]),
            {content_sha: content, empty_sha: ""},
        )

    def test_export_batches_ls_files_and_cat_file(self):
        content = "after\n"
        blob_sha = hashlib.sha1(b"blob %d\0%s" % (len(content), content.encode())).hexdigest()
        result, git_calls, large_calls = self._export(
            "M\0value.txt\0",
            f"100644 {blob_sha} 0\tvalue.txt\0",
            f"{blob_sha} blob {len(content)}\n{content}\n",
        )
        # One diff call plus one batched ls-files; one cat-file --batch total.
        self.assertEqual(len(git_calls), 2)
        self.assertEqual(len(large_calls), 1)
        self.assertEqual(large_calls[0][0], ("cat-file", "--batch"))
        self.assertEqual(large_calls[0][1], f"{blob_sha}\n")
        self.assertEqual(result["files"], [{
            "action": "write", "path": "value.txt", "mode": "100644",
            "content": content, "blob_sha": blob_sha, "size_bytes": len(content),
        }])
        self.assertEqual(result["total_bytes"], len(content))

    def test_export_uses_byte_lengths_for_multibyte_blobs_in_one_batch(self):
        first = "text: \u043f\u0440\u0438\u0432\u0435\u0442 \U0001f600\n"
        second = "second file\n"
        contents = [first, second]
        shas = [
            hashlib.sha1(
                b"blob " + str(len(content.encode("utf-8"))).encode("ascii")
                + b"\0" + content.encode("utf-8")
            ).hexdigest()
            for content in contents
        ]
        paths = ["first.txt", "second.txt"]
        name_status = "M\0first.txt\0M\0second.txt\0"
        ls_files = "".join(
            f"100644 {sha} 0\t{path}\0" for sha, path in zip(shas, paths)
        )
        batch = "".join(
            f"{sha} blob {len(content.encode('utf-8'))}\n{content}\n"
            for sha, content in zip(shas, contents)
        )

        result, git_calls, large_calls = self._export(name_status, ls_files, batch)

        self.assertEqual(len(git_calls), 2)
        self.assertEqual(len(large_calls), 1)
        self.assertEqual([item["content"] for item in result["files"]], contents)
        self.assertEqual([item["size_bytes"] for item in result["files"]], [
            len(content.encode("utf-8")) for content in contents
        ])
        self.assertEqual(result["total_bytes"], sum(
            len(content.encode("utf-8")) for content in contents
        ))

    def test_cat_file_batch_rejects_malformed_and_truncated_framing(self):
        sha = "a" * 40
        malformed = (
            f"{'b' * 40} blob 1\nx\n",
            f"{sha} tree 1\nx\n",
            f"{sha} blob +1\nx\n",
            f"{sha} blob 1\nx!",
            f"{sha} blob 2\nx\n",
            f"{sha} blob 1\nx\nextra",
        )
        for batch in malformed:
            with self.subTest(batch=batch), self.assertRaises(ValueError):
                delivery._parse_cat_file_batch(batch, [sha])

    def _large_export(self, **kwargs):
        content = "Русский текст 😀\n" * 2500
        data = content.encode("utf-8")
        sha = hashlib.sha256(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
        result, _, _ = self._export(
            "M\0value.txt\0", f"100644 {sha} 0\tvalue.txt\0",
            f"{sha} blob {len(data)}\n{content}\n", **kwargs,
        )
        return result

    def test_paged_export_reconstructs_exact_legacy_payload(self):
        full = self._large_export()
        first = self._large_export(page_offset=0)
        self.assertEqual(first["format"], "json-utf8-base64-v1")
        self.assertEqual(first["offset"], 0)
        self.assertEqual(first["verified_tree"], full["verified_tree"])
        digest = first["payload_sha256"]
        chunks = []
        page = first
        while True:
            data = base64.b64decode(page["data"], validate=True)
            self.assertLessEqual(len(data), 8192)
            self.assertLess(len(json.dumps(page).encode()), 16384)
            self.assertEqual(page["offset"], sum(map(len, chunks)))
            self.assertEqual(page["payload_sha256"], digest)
            chunks.append(data)
            if page["next_offset"] is None:
                break
            page = self._large_export(
                page_offset=page["next_offset"], expected_payload_sha256=digest,
            )
        payload = b"".join(chunks)
        self.assertEqual(len(payload), first["total_bytes"])
        self.assertEqual(hashlib.sha256(payload).hexdigest(), digest)
        self.assertEqual(json.loads(payload), full)

    def test_paged_export_rejects_bad_continuations(self):
        for kwargs in (
            {"page_offset": -1}, {"page_offset": True},
            {"page_offset": 1}, {"page_offset": 8192},
            {"page_offset": 0, "expected_payload_sha256": "wrong"},
            {"expected_payload_sha256": "a" * 64},
            {"page_offset": 8192, "expected_payload_sha256": "a" * 64},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self._large_export(**kwargs)
        page = self._large_export(page_offset=0)
        with self.assertRaises(ValueError):
            self._large_export(
                page_offset=8192 * 100,
                expected_payload_sha256=page["payload_sha256"],
            )

    def test_export_delete_needs_no_content_lookup(self):
        result, git_calls, large_calls = self._export("D\0gone.txt\0", "", "")
        self.assertEqual(result["files"], [{"action": "delete", "path": "gone.txt"}])
        self.assertEqual(len(git_calls), 1)
        self.assertEqual(large_calls, [])

    def test_export_rejects_unstaged_path(self):
        with self.assertRaisesRegex(ValueError, "not staged"):
            self._export("M\0value.txt\0", "", "")

    def test_export_rejects_binary_content(self):
        content = "a\x00b"
        blob_sha = hashlib.sha1(b"blob %d\0%s" % (len(content), content.encode())).hexdigest()
        with self.assertRaisesRegex(ValueError, "binary"):
            self._export(
                "M\0value.txt\0",
                f"100644 {blob_sha} 0\tvalue.txt\0",
                f"{blob_sha} blob {len(content)}\n{content}\n",
            )

    def test_export_rejects_blob_mismatch(self):
        content = "after\n"
        blob_sha = "f" * 40
        with self.assertRaisesRegex(ValueError, "do not match"):
            self._export(
                "M\0value.txt\0",
                f"100644 {blob_sha} 0\tvalue.txt\0",
                f"{blob_sha} blob {len(content)}\n{content}\n",
            )
if __name__ == "__main__":
    unittest.main()
