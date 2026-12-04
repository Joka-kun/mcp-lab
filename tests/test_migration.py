import hashlib, sys, tempfile, unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"scripts"))
from migrate_home_lab_runtime import MigrationError,collect_sources

class MigrationSelectionTests(unittest.TestCase):
    def _fixture(self,root):
        runtime=root/"runtime";candidates=root/"candidates";runtime.mkdir();candidates.mkdir()
        (runtime/"server.py").write_text("print('server')\n")
        (runtime/"active.py").write_text("VALUE = 1\n")
        (runtime/"excluded.py").write_text("VALUE = 2\n")
        (runtime/"collision.py").write_text("SOURCE = 'runtime'\n")
        (candidates/"collision.py").write_text("SOURCE = 'candidate'\n")
        (candidates/"candidate_only.py").write_text("VALUE = 3\n")
        return runtime, candidates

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

if __name__=="__main__":unittest.main()
