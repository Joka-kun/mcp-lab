"""Real MCP stdio contract of bounded, local Git history over synthetic Git/SQLite."""

from datetime import datetime, timedelta, timezone
import json
import subprocess
import unittest

from catalog_parity import PROFILES
from check import RUST, git, server
from check_project_catalog import call, error, repo_at
from check_project_git_branches import invoke_git, paired, register, refresh
from check_workspace_lifecycle import blank_fixture
from check_workspace_metadata import path_footprint
from check_workspace_rename import observe_fixture_open


TOOL = "project_git_history"
TRANSCRIPT_FORMAT = "--format=%H%x1f%an%x1f%aI%x1f%s"
SECRET = "synthetic-should-not-escape"
AUTHOR = "Renée Я"
EPOCH = 1730000000
ZONE = timezone(timedelta(hours=5, minutes=30))
DOC = "docs/Café guide.txt"


def fast_commit(mark, ref, subject, *, parent=None, merge=None, files=()):
    subject = subject.encode()
    identity = f"{AUTHOR} <fixture@example.invalid> {EPOCH + mark} +0530\n"
    native = (f"commit refs/heads/{ref}\nmark :{mark}\nauthor {identity}committer {identity}"
              f"data {len(subject)}\n").encode() + subject + b"\n"
    if parent is not None:
        native += f"from :{parent}\n".encode()
    if merge is not None:
        native += f"merge :{merge}\n".encode()
    for path, data in files:
        native += f"M 100644 inline {json.dumps(path, ensure_ascii=False)}\ndata {len(data)}\n".encode()
        native += data + b"\n"
    return native + b"\n"


def local_graph(base, repo):
    repo_at(base, repo, commit=False)
    git(base, repo, "symbolic-ref", "HEAD", "refs/heads/main")
    invoke_git(base, repo, "fast-import", "--quiet", input=b"".join((
        fast_commit(1, "main", "Foundation", files=[(DOC, b"one"), ("src/main", b"one")]),
        fast_commit(2, "main", "Notes — 雪", parent=1, files=[(DOC, b"two"), ("--all", b"literal")]),
        fast_commit(3, "feature", "Feature", parent=1, files=[("src/main", b"two")]),
        fast_commit(4, "main", "Do not return this merge", parent=2, merge=3, files=[("src/main", b"two")]),
        fast_commit(5, "unrelated", "Do not return this other branch"),
    )))
    assert not invoke_git(base, repo, "remote").strip()
    return [invoke_git(base, repo, "rev-parse", ref).strip().decode()
            for ref in ("HEAD^2", "HEAD^1", "HEAD~2")]


class GitHistoryParity(unittest.TestCase):
    def exact(self, py, rs, **args):
        left, right = call(py, TOOL, args), call(rs, TOOL, args)
        self.assertEqual(right, left)  # includes exact text, keys, array order and JSON content
        self.assertNotIn(SECRET, json.dumps(right))
        return right

    def read(self, py, rs, **args):
        result = self.exact(py, rs, **args)
        self.assertFalse(result["isError"], result)
        data = result["structuredContent"]
        self.assertEqual(json.loads(result["content"][0]["text"]), data)
        self.assertEqual(list(data), ["commits", "limit", "path"])
        for commit in data["commits"]:
            self.assertEqual(list(commit), ["sha", "author", "date", "subject"])
        return data

    def test_closed_local_head_history_and_filters_all_roles(self):
        with blank_fixture() as (base, fixture, original, _, snapshot, py_env, rust_env):
            local = fixture / "selected"
            object_ids = local_graph(base, local)
            wid = register(py_env, "Café Straße", local)
            # Detach a real SHA-256 HEAD; keep the SHA-1 fixture's actual named branch and merge.
            other = fixture / "detached"
            sha256 = repo_at(base, other, object_format="sha256")
            git(base, other, "checkout", "--detach", "-q", sha256)
            other_id = register(py_env, wid, other)  # also tests ID-before-name precedence
            unborn = fixture / "unborn"
            repo_at(base, unborn, commit=False)
            empty = register(py_env, "Unborn", unborn)
            probe = local / DOC
            probe.parent.mkdir()
            probe.write_text(SECRET)
            attributes = local / ".gitattributes"
            attributes.write_text("docs/* from_worktree\n")
            (local / ".mailmap").write_text(f"Mapped <mapped@example.invalid> {AUTHOR} <fixture@example.invalid>\n")
            git(base, local, "config", "log.mailmap", "true")
            refresh(original, snapshot)
            before = path_footprint(base)
            for role, flags in PROFILES.items():
                with self.subTest(role=role), paired(py_env, rust_env, flags) as (py, rs):
                    self.assertEqual(py.list_tools()[TOOL], rs.list_tools()[TOOL])
                    actual = self.read(py, rs, workspace_id=wid, ignored_extra=SECRET)
                    self.assertEqual(actual, self.read(py, rs, workspace_id="  Cafe\u0301 STRASSE  ", path=None))
                    self.assertEqual(actual, {
                        "commits": [
                            {"sha": oid, "author": AUTHOR,
                             "date": datetime.fromtimestamp(EPOCH + mark, ZONE).isoformat(), "subject": subject}
                            for oid, mark, subject in zip(object_ids, (3, 2, 1),
                                                         ("Feature", "Notes — 雪", "Foundation"))
                        ],
                        "limit": 20, "path": None,
                    })
                    self.assertEqual(self.read(py, rs, workspace_id=other_id)["commits"][0]["sha"], sha256)
                    self.assertEqual(len(sha256), 64)
                    self.assertEqual(self.exact(py, rs, workspace_id=empty), error(TOOL))
                    with observe_fixture_open(probe) as opened:
                        for path, indexes in (
                            (None, (0, 1, 2)), ("", (0, 1, 2)), (DOC, (1, 2)),
                            (str(probe), (1, 2)), ("docs", (1, 2)), (":(top,glob)docs/*.txt", (1, 2)),
                            (":(icase)DOCS/CAFé GUIDE.TXT", (1, 2)),
                            ("--all", (1,)), ("absent", ()),
                        ):
                            result = self.read(py, rs, workspace_id=wid, path=path)
                            self.assertEqual(result["path"], path)
                            self.assertEqual([x["sha"] for x in result["commits"]], [object_ids[i] for i in indexes])
                        self.assertFalse(opened(), "history does not open worktree contents")
                        probe.read_bytes()
                        self.assertTrue(opened())
                    # Python accepts worktree-attribute selection; it isn't
                    # evidence about the closed commit tree mounted in Rust.
                    dependent = {"workspace_id": wid, "path": ":(attr:from_worktree)docs/*"}
                    self.assertFalse(call(py, TOOL, dependent)["isError"])
                    with observe_fixture_open(snapshot) as opened, observe_fixture_open(attributes) as read_attrs:
                        self.assertEqual(call(rs, TOOL, dependent), error(TOOL))
                        self.assertFalse(opened())
                        self.assertFalse(read_attrs())
                        snapshot.read_bytes()
                        attributes.read_bytes()
                        self.assertTrue(opened())
                        self.assertTrue(read_attrs())
            self.assertEqual(path_footprint(base), before)

    def test_real_limit_default_and_safe_validation_all_roles(self):
        with blank_fixture() as (base, fixture, original, _, snapshot, py_env, rust_env):
            bulk = fixture / "long"
            repo_at(base, bulk, commit=False)
            git(base, bulk, "symbolic-ref", "HEAD", "refs/heads/main")
            invoke_git(base, bulk, "fast-import", "--quiet", input=b"".join(
                fast_commit(i, "main", f"Commit {i}", parent=i - 1 if i > 1 else None) for i in range(1, 206)
            ))
            wid = register(py_env, "Long", bulk)
            refresh(original, snapshot)
            before = path_footprint(base)
            for role, flags in PROFILES.items():
                with self.subTest(role=role), paired(py_env, rust_env, flags) as (py, rs):
                    for supplied, count in ((True, 1), (1, 1), (1.0, 1), (" +0_1.00 ", 1),
                                            ("\xa02\u0085", 2), (200, 200), ("0200", 200)):
                        value = self.read(py, rs, workspace_id=wid, limit=supplied)
                        self.assertEqual(value["limit"], count)
                        self.assertEqual([x["subject"] for x in value["commits"]],
                                         [f"Commit {i}" for i in range(205, 205 - count, -1)])
                    self.assertEqual(len(self.read(py, rs, workspace_id=wid)["commits"]), 20)
                    for args in ({"limit": False}, {"limit": -1}, {"limit": 201}, {"limit": 10**80},
                                 {"path": "../" + SECRET}, {"path": str(base / SECRET)},
                                 {"path": SECRET + "\x00"}, {"path": ":(bogus)" + SECRET}):
                        self.assertEqual(self.exact(py, rs, workspace_id=wid, **args), error(TOOL))
                    for args, reason in (
                        ({}, "Field required"),
                        ({"workspace_id": [SECRET]}, "Input should be a valid string"),
                        ({"workspace_id": wid, "path": [SECRET]}, "Input should be a valid string"),
                        ({"workspace_id": wid, "limit": "1.00000000000000001"}, "Input should be a valid integer"),
                        ({"workspace_id": wid, "limit": "1e0"}, "Input should be a valid integer"),
                        ({"workspace_id": wid, "limit": SECRET}, "Input should be a valid integer"),
                        ({"workspace_id": wid, "limit": 1.5}, "Input should be a valid integer"),
                        ({"workspace_id": wid, "limit": None}, "Input should be a valid integer"),
                    ):
                        for item in (call(py, TOOL, args), candidate := call(rs, TOOL, args)):
                            self.assertTrue(item["isError"])
                            self.assertNotIn("structuredContent", item)
                            self.assertIn(reason, item["content"][0]["text"])
                        self.assertNotIn(SECRET, json.dumps(candidate))
            self.assertEqual(path_footprint(base), before)

    def test_git_output_overflow_and_invalid_wire_rows(self):
        with blank_fixture() as (base, fixture, original, _, snapshot, py_env, rust_env):
            ids = []
            for name, subject in (("overflow", "x" * (512 * 1024 + 128)), ("separator", "x\u2028y")):
                project = fixture / name
                repo_at(base, project, commit=False)
                git(base, project, "symbolic-ref", "HEAD", "refs/heads/main")
                invoke_git(base, project, "fast-import", "--quiet", input=fast_commit(1, "main", subject))
                actual = invoke_git(base, project, "log", "--no-merges", TRANSCRIPT_FORMAT)
                if name == "overflow":
                    self.assertGreater(len(actual), 512 * 1024)
                else:
                    self.assertIn("\u2028".encode(), actual)
                ids.append(register(py_env, name, project))
            refresh(original, snapshot)
            before = path_footprint(base)
            with paired(py_env, rust_env, PROFILES["full"]) as (py, rs):
                for wid in ids:
                    self.assertEqual(self.exact(py, rs, workspace_id=wid), error(TOOL))
            self.assertEqual(path_footprint(base), before)

    def test_no_external_config_objects_or_signature_helper(self):
        with blank_fixture() as (base, fixture, original, _, snapshot, py_env, rust_env):
            outside = base / "outside"
            external_oid = repo_at(base, outside)
            config = outside / ".git/config"
            config.write_text(config.read_text() + f"\n[remote \"origin\"]\n\turl = https://fixture:{SECRET}@example.invalid/repo\n")
            external_object = outside / ".git/objects" / external_oid[:2] / external_oid[2:]
            refusal = [register(py_env, "Outside", outside)]
            for name in ("config-link", "include", "alternate", "git-link", "signature"):
                project = fixture / name
                root = repo_at(base, project)
                metadata = project / ".git"
                wid = register(py_env, name, project)
                if name == "config-link":
                    (metadata / "config").unlink()
                    (metadata / "config").symlink_to(config)
                elif name == "include":
                    git(base, project, "config", "include.path", str(config))
                elif name == "alternate":
                    (metadata / "objects/info/alternates").write_text(f"{external_object.parents[1]}\n")
                elif name == "git-link":
                    metadata.rename(project / ".own")
                    metadata.symlink_to(outside / ".git", target_is_directory=True)
                else:
                    signed = wid
                    helper = metadata / "not-a-signature-verifier"
                    helper.write_text("#!/usr/bin/git --version\n")
                    helper.chmod(0o700)
                    git(base, project, "config", "log.showSignature", "true")
                    git(base, project, "config", "gpg.program", str(helper))
                    git(base, project, "remote", "add", "synthetic",
                        f"https://fixture:{SECRET}@example.invalid/not-contacted")
                    git(base, project, "update-ref", "refs/remotes/synthetic/other", root)
                    tree = invoke_git(base, project, "rev-parse", f"{root}^{{tree}}").strip().decode()
                    synthetic_signature = (
                        f"tree {tree}\nauthor Fixture <fixture@example.invalid> {EPOCH} +0000\n"
                        f"committer Fixture <fixture@example.invalid> {EPOCH} +0000\n"
                        "gpgsig -----BEGIN PGP SIGNATURE-----\n \n artificial-non-signature\n"
                        " -----END PGP SIGNATURE-----\n\nNo helper required\n"
                    )
                    expected = invoke_git(base, project, "hash-object", "-t", "commit", "-w", "--stdin",
                                          input=synthetic_signature.encode()).strip().decode()
                    git(base, project, "update-ref", "HEAD", expected)
                    continue
                refusal.append(wid)
            refresh(original, snapshot)
            before = path_footprint(base)
            for role, flags in PROFILES.items():
                with self.subTest(role=role), server("rust", rust_env, [RUST, *flags], stderr=subprocess.DEVNULL) as (rs, _):
                    with (observe_fixture_open(config) as config_open,
                          observe_fixture_open(external_object) as object_open,
                          observe_fixture_open(helper) as helper_open):
                        for wid in refusal:
                            self.assertEqual(call(rs, TOOL, {"workspace_id": wid}), error(TOOL))
                        self.assertFalse(config_open() or object_open() or helper_open())
                        result = call(rs, TOOL, {"workspace_id": signed})
                        self.assertEqual([x["sha"] for x in result["structuredContent"]["commits"]], [expected])
                        self.assertNotIn(SECRET, json.dumps(result))
                        self.assertFalse(config_open() or object_open() or helper_open())
                        for path, seen in ((config, config_open), (external_object, object_open), (helper, helper_open)):
                            path.read_bytes()
                            self.assertTrue(seen())
            self.assertEqual(path_footprint(base), before)


if __name__ == "__main__":
    unittest.main()
