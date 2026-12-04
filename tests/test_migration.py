import hashlib,json,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"scripts"))
from migrate_home_lab_runtime import MigrationError,collect_sources,migrate,sha256_bytes

class MigrationSelectionTests(unittest.TestCase):
    def _fixture(self,root):
        runtime=root/"runtime";candidates=root/"candidates";runtime.mkdir();candidates.mkdir()
        (runtime/"server.py").write_text("print('server')\n")
        (runtime/"active.py").write_text("VALUE = 1\n")
        (runtime/"excluded.py").write_text("VALUE = 2\n")
        (runtime/"collision.py").write_text("SOURCE = 'runtime'\n")
        (candidates/"collision.py").write_text("SOURCE = 'candidate'\n")
        (candidates/"candidate_only.py").write_text("VALUE = 3\n")
        return runtime,candidates
    def test_exclusion_candidate_and_collision_rules(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);self._fixture(root)
            a=(root/"runtime"/"collision.py").read_bytes();b=(root/"candidates"/"collision.py").read_bytes()
            allow={"collision.py":(hashlib.sha256(a).hexdigest()[:12],hashlib.sha256(b).hexdigest()[:12])}
            selected,manifest=collect_sources(root,expected_runtime_count=4,candidates=("collision.py","candidate_only.py"),
                excluded=frozenset({"excluded.py"}),collision_allow=allow,expected_imported_count=4)
            self.assertNotIn("excluded.py",selected);self.assertEqual(selected["collision.py"],a)
            self.assertIn("candidate_only.py",selected);self.assertEqual(manifest["imported_python_file_count"],4)
    def test_unreviewed_collision_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);self._fixture(root)
            with self.assertRaises(MigrationError):
                collect_sources(root,expected_runtime_count=4,candidates=("collision.py",),
                    excluded=frozenset({"excluded.py"}),collision_allow={},expected_imported_count=4)
    def test_missing_selected_candidate_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);self._fixture(root)
            with self.assertRaises(MigrationError):
                collect_sources(root,expected_runtime_count=4,candidates=("missing.py",),excluded=frozenset({"excluded.py"}),collision_allow={})
    def test_symlink_input_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);runtime,candidates=self._fixture(root)
            (runtime/"linked.py").symlink_to(runtime/"active.py")
            with self.assertRaises(MigrationError):
                collect_sources(root,expected_runtime_count=5,candidates=("candidate_only.py",),
                    excluded=frozenset({"excluded.py"}),collision_allow={})

class MigrationPreflightTests(unittest.TestCase):
    def test_read_only_check_qualifies_without_copying(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);source=root/"source"
            server=b"print('mcp')\n"
            metadata={"server_sha256":sha256_bytes(b"server"),"selected_candidate_inputs":[]}
            with patch("migrate_home_lab_runtime.verify_selector",return_value=(None,b"mcp==1.30.0\n",b"server")):
                with patch("migrate_home_lab_runtime.collect_sources",return_value=({"server.py":server},metadata)):
                    with patch("migrate_home_lab_runtime.check_runtime_toolchain") as toolchain:
                        with patch("migrate_home_lab_runtime.compile_sources") as compile_check:
                            with patch("migrate_home_lab_runtime.scan_secrets") as secret_check:
                                result=migrate(root,source)
            self.assertEqual(result,0)
            toolchain.assert_called_once();compile_check.assert_called_once();secret_check.assert_called_once()
            self.assertFalse((root/"runtime").exists())
            self.assertFalse((root/".venv").exists())
    def test_migration_script_has_no_apply_install_or_publish_entrypoints(self):
        source=(ROOT/"scripts"/"migrate_home_lab_runtime.py").read_text()
        self.assertNotIn("def install_runtime",source)
        self.assertNotIn("def publish_runtime",source)
        self.assertNotIn("def verify_imported_runtime",source)
        self.assertNotIn(".venv",source)

if __name__=="__main__":unittest.main()
