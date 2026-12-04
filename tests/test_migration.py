import hashlib, json, subprocess, sys, tempfile, unittest
from unittest.mock import patch
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"scripts"))
from migrate_home_lab_runtime import MigrationError,collect_sources,publish_runtime,verify_imported_runtime,migrate,sha256_bytes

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


class MigrationPreflightTests(unittest.TestCase):
    def test_dry_run_checks_toolchain_syntax_and_secrets_without_copying(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);source=root/"source"
            server=b"print('mcp')\n"
            metadata={"server_sha256":sha256_bytes(b"server"),"selected_candidate_inputs":[]}
            with patch("migrate_home_lab_runtime.verify_selector",return_value=(None,b"mcp==1.30.0\n",b"server")):
                with patch("migrate_home_lab_runtime.collect_sources",return_value=({"server.py":server},metadata)):
                    with patch("migrate_home_lab_runtime.check_runtime_toolchain") as toolchain:
                        with patch("migrate_home_lab_runtime.compile_sources") as compile_check:
                            with patch("migrate_home_lab_runtime.scan_secrets") as secret_check:
                                result=migrate(root,source,apply=False,install=False,publish=False)
            self.assertEqual(result,0)
            toolchain.assert_called_once()
            compile_check.assert_called_once()
            secret_check.assert_called_once()
            self.assertFalse((root/"runtime").exists())
            self.assertFalse((root/".venv").exists())


class MigrationAcceptanceTests(unittest.TestCase):
    def test_imported_runtime_requires_41_or_42_tools_and_no_tool_calls(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);(root/".venv"/"bin").mkdir(parents=True)
            (root/".venv"/"bin"/"python").write_text("")
            (root/"scripts").mkdir();(root/"scripts"/"verify_runtime.py").write_text("")
            (root/"runtime").mkdir()
            (root/"runtime"/"SOURCE-MANIFEST.json").write_text("{}\n")
            names=[f"tool_{index}" for index in range(41)]
            catalogue=[{"name":name,"description":"","inputSchema":{"type":"object","properties":{}}} for name in names]
            report={"status":"PASS","tool_count":41,"tools_called":0,"catalogue_sha256":"a"*64,
                "tool_names":names,"catalogue":catalogue}
            completed=subprocess.CompletedProcess([],0,json.dumps(report),"")
            created=[]
            with patch("migrate_home_lab_runtime.subprocess.run",return_value=completed), \
                 patch("migrate_home_lab_runtime.scan_secrets"):
                result=verify_imported_runtime(root,created)
            snapshot=json.loads((root/"runtime"/"TOOL-CATALOGUE.json").read_text())
            self.assertEqual(result["tool_count"],41)
            self.assertEqual(len(snapshot["tools"]),41)
            self.assertEqual(len(snapshot["source_manifest_sha256"]),64)
            self.assertIn(root/"runtime"/"TOOL-CATALOGUE.json",created)

    def test_imported_runtime_rejects_unexpected_tool_count(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);(root/".venv"/"bin").mkdir(parents=True)
            (root/".venv"/"bin"/"python").write_text("")
            (root/"scripts").mkdir();(root/"scripts"/"verify_runtime.py").write_text("")
            (root/"runtime").mkdir()
            names=[f"tool_{index}" for index in range(43)]
            catalogue=[{"name":name,"description":"","inputSchema":{"type":"object","properties":{}}} for name in names]
            report={"status":"PASS","tool_count":43,"tools_called":0,"catalogue_sha256":"a"*64,
                "tool_names":names,"catalogue":catalogue}
            completed=subprocess.CompletedProcess([],0,json.dumps(report),"")
            with patch("migrate_home_lab_runtime.subprocess.run",return_value=completed):
                with self.assertRaises(MigrationError):verify_imported_runtime(root,[])


class MigrationPublishTests(unittest.TestCase):
    def test_publish_retries_push_when_commit_already_exists_locally(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)/"repo";root.mkdir()
            remote=Path(temporary)/"origin.git"
            subprocess.run(["git","init","--bare",str(remote)],check=True,capture_output=True,text=True)
            def git(*args):
                return subprocess.run(["git",*args],cwd=root,check=True,capture_output=True,text=True)
            git("init","-b","feat/lean-runtime-migration")
            git("config","user.name","MCP Lab Test")
            git("config","user.email","mcp-lab-test@example.invalid")
            runtime=root/"runtime";runtime.mkdir()
            (runtime/"server.py").write_text("print('server')\n")
            (runtime/"requirements.lock").write_text("mcp==1.30.0\n")
            (runtime/"SOURCE-MANIFEST.json").write_text("{}\n")
            (runtime/"TOOL-CATALOGUE.json").write_text("{}\n")
            git("add","runtime")
            git("commit","-m","migration commit created before a failed push")
            git("remote","add","origin",str(remote))

            publish_runtime(root,["server.py"])
            local_head=git("rev-parse","HEAD").stdout.strip()
            remote_head=subprocess.run(
                ["git","--git-dir",str(remote),"rev-parse","refs/heads/feat/lean-runtime-migration"],
                check=True,capture_output=True,text=True
            ).stdout.strip()
            self.assertEqual(remote_head,local_head)

            # A second retry is a no-op push, not a second migration commit.
            publish_runtime(root,["server.py"])
            self.assertEqual(git("rev-parse","HEAD").stdout.strip(),local_head)

if __name__=="__main__":unittest.main()
