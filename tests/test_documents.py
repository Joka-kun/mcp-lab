from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab.documents import DocumentCollectionError, list_collections, list_documents, read_document


class DocumentCollectionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "documents"
        self.root.mkdir()

    def config(self, mapping=None, base=None):
        values = {
            "MCP_LAB_DOCUMENT_COLLECTIONS_JSON": json.dumps(mapping or {"personal": str(self.root)}),
            "MCP_LAB_DOCUMENT_COLLECTIONS_BASE": base or "",
        }
        return patch.dict(os.environ, values, clear=False)

    def test_default_is_empty(self):
        with patch.dict(os.environ, {"MCP_LAB_DOCUMENT_COLLECTIONS_JSON": "", "MCP_LAB_DOCUMENT_COLLECTIONS_BASE": ""}, clear=False):
            self.assertEqual(list_collections(), [])
            with self.assertRaises(DocumentCollectionError):
                list_documents("personal")

    def test_bad_duplicate_broad_or_missing_roots_fail_closed(self):
        invalid = (
            "[]", '{"personal":"/tmp/a","personal":"/tmp/b"}',
            json.dumps({"Personal": str(self.root)}), json.dumps({"personal": "relative"}),
            json.dumps({"personal": "/"}), json.dumps({"personal": str(self.root), "other": str(self.root)}),
            json.dumps({"personal": None}), json.dumps({"personal": str(self.root / "missing")}),
        )
        for raw in invalid:
            with self.subTest(raw=raw), patch.dict(os.environ, {
                "MCP_LAB_DOCUMENT_COLLECTIONS_JSON": raw, "MCP_LAB_DOCUMENT_COLLECTIONS_BASE": "",
            }, clear=False), self.assertRaises(DocumentCollectionError):
                list_collections()

    def test_symlink_root_and_outside_base_are_refused(self):
        alias = self.root.parent / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        with patch.dict(os.environ, {
            "MCP_LAB_DOCUMENT_COLLECTIONS_JSON": json.dumps({"personal": str(alias)}),
            "MCP_LAB_DOCUMENT_COLLECTIONS_BASE": "",
        }, clear=False), self.assertRaises(DocumentCollectionError):
            list_collections()
        outside = self.root.parent / "outside"
        outside.mkdir()
        with self.config({"personal": str(outside)}, base=str(self.root)):
            with self.assertRaises(DocumentCollectionError):
                list_collections()

    def test_listing_is_shallow_metadata_only_and_hides_secrets(self):
        (self.root / "notes.md").write_text("private body", encoding="utf-8")
        (self.root / "nested").mkdir()
        (self.root / ".hidden.md").write_text("hidden", encoding="utf-8")
        (self.root / ".env").write_text("secret", encoding="utf-8")
        (self.root / "credentials.json").write_text("secret", encoding="utf-8")
        (self.root / "secrets.json").write_text("secret", encoding="utf-8")
        (self.root / "archive.pdf").write_bytes(b"%PDF")
        (self.root / "id_rsa").write_text("key", encoding="utf-8")
        outside = self.root.parent / "outside.md"
        outside.write_text("outside", encoding="utf-8")
        (self.root / "escape.md").symlink_to(outside)
        (self.root / "linked.md").write_text("hard link", encoding="utf-8")
        os.link(self.root / "linked.md", self.root / "linked-copy.md")
        with self.config():
            result = list_documents("personal")
        self.assertEqual([x["name"] for x in result["entries"]], ["nested", "notes.md"])
        self.assertNotIn("private body", str(result))
        self.assertNotIn(str(self.root), str(result))

    def test_read_preserves_unicode_and_hashes_content(self):
        content = "Заметка — literal replacement: \ufffd\n"
        (self.root / "notes.md").write_text(content, encoding="utf-8")
        with self.config():
            result = read_document("personal", "notes.md")
        self.assertEqual(result["content"], content)
        self.assertEqual(result["size_bytes"], len(content.encode("utf-8")))
        self.assertEqual(len(result["sha256"]), 64)
        self.assertNotIn(str(self.root), str(result))

    def test_traversal_symlinks_hardlinks_binary_and_oversize_are_refused(self):
        (self.root / "ok.md").write_text("ok", encoding="utf-8")
        (self.root / "bad.md").write_bytes(b"\xff")
        (self.root / "binary.md").write_bytes(b"\x00binary")
        (self.root / "large.md").write_bytes(b"x" * (256 * 1024 + 1))
        outside = self.root.parent / "outside.md"
        outside.write_text("outside", encoding="utf-8")
        (self.root / "link.md").symlink_to(outside)
        (self.root / "hard.md").write_text("linked", encoding="utf-8")
        os.link(self.root / "hard.md", self.root / "hard-copy.md")
        with self.config():
            self.assertEqual(read_document("personal", "ok.md")["content"], "ok")
            for path in ("../outside.md", ".env", ".git/config", "credentials/token.txt", "x.pdf",
                         "bad.md", "binary.md", "large.md", "link.md", "hard.md"):
                with self.subTest(path=path), self.assertRaises(DocumentCollectionError):
                    read_document("personal", path)

    def test_deny_sensitive_names_in_listing_and_reads_and_refuse_fifos(self):
        names = ("CrEdEnTiAlS.json", "passwords.txt", "id_rsa.txt", "secret-prod.yaml", "api_key.ini")
        for name in names:
            (self.root / name).write_text("private body")
        os.mkfifo(self.root / "special.md")
        with self.config():
            self.assertEqual(list_documents("personal")["entries"], [])
            for name in (*names, "special.md"):
                with self.subTest(name=name), self.assertRaises(DocumentCollectionError) as error:
                    read_document("personal", name)
                self.assertNotIn("private body", str(error.exception))

    def test_link_substitution_after_config_validation_is_refused(self):
        from mcp_lab import documents
        outside = self.root.parent / "outside"
        outside.mkdir()
        (outside / "note.md").write_text("private body")
        directory = self.root / "nested"
        directory.mkdir()
        original = documents._open_dir

        def swap(root, parts):
            directory.rename(root / "old")
            directory.symlink_to(outside, target_is_directory=True)
            return original(root, parts)

        with self.config(), patch.object(documents, "_open_dir", side_effect=swap):
            with self.assertRaises(DocumentCollectionError):
                read_document("personal", "nested/note.md")

    def test_listing_is_bounded_and_config_is_reloaded(self):
        for index in range(205):
            (self.root / f"{index:03}.txt").write_text("x", encoding="utf-8")
        with self.config():
            result = list_documents("personal")
            self.assertEqual(len(result["entries"]), 200)
            self.assertTrue(result["truncated"])
            with patch.dict(os.environ, {"MCP_LAB_DOCUMENT_COLLECTIONS_JSON": ""}, clear=False):
                self.assertEqual(list_collections(), [])


if __name__ == "__main__":
    unittest.main()
