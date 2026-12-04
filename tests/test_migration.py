import hashlib,json,os,sys,tempfile,unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"scripts"))
from migrate_runtime import MigrationError,collect_sources,compile_source_bytes,migrate,main as migration_main,sha256_bytes,stage_snapshot,read_regular_file,validate_selector_bytes,CANDIDATES,EXCLUDED,check_runtime_toolchain,verify_deployed,EXPECTED_DEPLOYED_VERSIONS,validate_registrations,validate_product_lock,_open_directory,_read_regular_file_at

class MigrationSelectionTests(unittest.TestCase):
    def _fixture(self,root):
        runtime=root/"runtime";candidates=root/"candidates";deployment=root/"deployment"
        runtime.mkdir();candidates.mkdir();deployment.mkdir()
        (runtime/"server.py").write_text("print('server')\n")
        (runtime/"active.py").write_text("VALUE = 1\n")
        (runtime/"excluded.py").write_text("VALUE = 2\n")
        (runtime/"collision.py").write_text("SOURCE = 'runtime'\n")
        (candidates/"collision.py").write_text("SOURCE = 'candidate'\n")
        (candidates/"candidate_only.py").write_text("VALUE = 3\n")
        markers=[*CANDIDATES,*EXCLUDED,"homelab_scoped_router_candidate.py:1cf70937d65e:58eee02245e6"]
        (deployment/"deploy_runtime_20261130.sh").write_text("\n".join(markers))
        (root/"runtime-requirements.lock.txt").write_text("pip==24.0\n")
        return runtime,candidates
    def _collect(self,root,**kwargs):
        selector=(root/"deployment/deploy_runtime_20261130.sh").read_bytes()
        lock=(root/"runtime-requirements.lock.txt").read_bytes()
        server=(root/"runtime/server.py").read_bytes()
        with patch("migrate_runtime.EXPECTED_SELECTOR_SHA256",sha256_bytes(selector)):
            with patch("migrate_runtime.EXPECTED_SOURCE_FREEZE_SHA256",sha256_bytes(lock)):
                with patch("migrate_runtime.EXPECTED_SERVER_SHA256",sha256_bytes(server)):
                    return collect_sources(root,**kwargs)

    def test_relative_source_root_is_rejected(self):
        with self.assertRaisesRegex(MigrationError,"source root must be absolute"):
            collect_sources(Path("relative-source"))

    def test_selector_hash_and_module_markers_are_required(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);self._fixture(root)
            selector=(root/"deployment/deploy_runtime_20261130.sh").read_bytes()
            lock=(root/"runtime-requirements.lock.txt").read_bytes()
            server=(root/"runtime/server.py").read_bytes()
            with patch("migrate_runtime.EXPECTED_SELECTOR_SHA256",sha256_bytes(selector)), patch("migrate_runtime.EXPECTED_SOURCE_FREEZE_SHA256",sha256_bytes(lock)), patch("migrate_runtime.EXPECTED_SERVER_SHA256",sha256_bytes(server)):
                validate_selector_bytes(selector,lock,server)
                with self.assertRaisesRegex(MigrationError,"deployment selector changed"):
                    validate_selector_bytes(selector+b"changed",lock,server)
                with self.assertRaisesRegex(MigrationError,"runtime dependency lock changed"):
                    validate_selector_bytes(selector,lock+b"changed",server)
                with self.assertRaisesRegex(MigrationError,"canonical server.py changed"):
                    validate_selector_bytes(selector,lock,server+b"changed")
                incomplete=b"reviewed but incomplete"
                with patch("migrate_runtime.EXPECTED_SELECTOR_SHA256",sha256_bytes(incomplete)):
                    with self.assertRaisesRegex(MigrationError,"selector contents do not match"):
                        validate_selector_bytes(incomplete,lock,server)
    def test_exclusion_candidate_and_collision_rules(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);self._fixture(root)
            a=(root/"runtime"/"collision.py").read_bytes();b=(root/"candidates"/"collision.py").read_bytes()
            allow={"collision.py":(hashlib.sha256(a).hexdigest()[:12],hashlib.sha256(b).hexdigest()[:12])}
            selected,manifest,_=self._collect(root,expected_runtime_count=4,candidates=("collision.py","candidate_only.py"),
                excluded=frozenset({"excluded.py"}),collision_allow=allow,expected_imported_count=4)
            self.assertNotIn("excluded.py",selected);self.assertEqual(selected["collision.py"],a)
            self.assertIn("candidate_only.py",selected);self.assertEqual(manifest["imported_python_file_count"],4)
    def test_collision_uses_already_selected_runtime_bytes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);self._fixture(root)
            a=(root/"runtime/collision.py").read_bytes()
            b=(root/"candidates/collision.py").read_bytes()
            allow={"collision.py":(sha256_bytes(a)[:12],sha256_bytes(b)[:12])}
            labels=[]
            def read_at(*args,**kwargs):
                labels.append(str(args[3] if len(args)>3 else kwargs.get("label","")))
                return _read_regular_file_at(*args,**kwargs)
            with patch("migrate_runtime._read_regular_file_at",side_effect=read_at):
                selected,_,_=self._collect(root,expected_runtime_count=4,candidates=("collision.py","candidate_only.py"),
                    excluded=frozenset({"excluded.py"}),collision_allow=allow,expected_imported_count=4)
            self.assertEqual(selected["collision.py"],a)
            self.assertEqual(sum(label.endswith("/runtime/collision.py") for label in labels),1)

    def test_unreviewed_collision_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);self._fixture(root)
            with self.assertRaises(MigrationError):
                self._collect(root,expected_runtime_count=4,candidates=("collision.py",),
                    excluded=frozenset({"excluded.py"}),collision_allow={},expected_imported_count=4)
    def test_missing_selected_candidate_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);self._fixture(root)
            with self.assertRaises(MigrationError):
                self._collect(root,expected_runtime_count=4,candidates=("missing.py",),excluded=frozenset({"excluded.py"}),collision_allow={})
    def test_symlink_input_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);runtime,candidates=self._fixture(root)
            (runtime/"linked.py").symlink_to(runtime/"active.py")
            with self.assertRaises(MigrationError):
                self._collect(root,expected_runtime_count=5,candidates=("candidate_only.py",),
                    excluded=frozenset({"excluded.py"}),collision_allow={})

    def test_explicit_empty_collision_allowlist_rejects_default_collision(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);self._fixture(root)
            a=(root/"runtime/collision.py").read_bytes()
            b=(root/"candidates/collision.py").read_bytes()
            allow={"collision.py":(sha256_bytes(a)[:12],sha256_bytes(b)[:12])}
            with patch("migrate_runtime.COLLISION_ALLOW",allow):
                with self.assertRaisesRegex(MigrationError,"unreviewed basename collision"):
                    self._collect(root,expected_runtime_count=4,candidates=("collision.py","candidate_only.py"),
                        excluded=frozenset({"excluded.py"}),collision_allow={},expected_imported_count=4)
    def test_dangling_candidate_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);self._fixture(root)
            (root/"candidates/active.py").symlink_to(root/"missing")
            with self.assertRaisesRegex(MigrationError,"symlinked candidate"):
                self._collect(root,expected_runtime_count=4,candidates=("active.py",),
                    excluded=frozenset({"excluded.py"}),expected_imported_count=3)
    @unittest.skipUnless(hasattr(os,"mkfifo"),"POSIX FIFO")
    def test_fifo_rejected_without_waiting_for_writer(self):
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/"pipe.py";os.mkfifo(path)
            with self.assertRaisesRegex(MigrationError,"not a regular file"):
                read_regular_file(path)
    def test_read_regular_file_rejects_symlinked_parent_components(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);real=root/"real";real.mkdir()
            (real/"module.py").write_text("VALUE = 1\n")
            linked=root/"linked";linked.symlink_to(real,target_is_directory=True)
            with self.assertRaisesRegex(MigrationError,"source parent"):
                read_regular_file(linked/"module.py")

    def test_source_root_replacement_during_collection_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent=Path(temporary);root=parent/"source";root.mkdir();self._fixture(root)
            original=_read_regular_file_at
            def replace_root(dir_fd,name,max_bytes,label):
                data=original(dir_fd,name,max_bytes,label)
                if label.endswith("/runtime/server.py"):
                    root.rename(parent/"source-original")
                    root.mkdir()
                return data
            with patch("migrate_runtime._read_regular_file_at",side_effect=replace_root):
                with self.assertRaisesRegex(MigrationError,"source root changed during verification"):
                    self._collect(root,expected_runtime_count=4,candidates=("candidate_only.py",),
                        excluded=frozenset({"excluded.py"}),expected_imported_count=4)

    def test_runtime_directory_change_during_collection_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);runtime,candidates=self._fixture(root)
            original=_read_regular_file_at
            def mutate(dir_fd,name,max_bytes,label):
                data=original(dir_fd,name,max_bytes,label)
                if name=="active.py":
                    (runtime/"late.py").write_text("VALUE = 4\n")
                return data
            with patch("migrate_runtime._read_regular_file_at",side_effect=mutate):
                with self.assertRaisesRegex(MigrationError,"runtime source directory changed"):
                    self._collect(root,expected_runtime_count=4,candidates=("candidate_only.py",),
                        excluded=frozenset({"excluded.py"}),expected_imported_count=4)

    def test_deployed_directory_change_during_parity_check_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);selected={"server.py":b"pass\n"}
            (root/"server.py").write_bytes(selected["server.py"])
            manifest={**EXPECTED_DEPLOYED_VERSIONS,"files":{"server.py":sha256_bytes(selected["server.py"])}}
            (root/"deployment_sha256.json").write_text(json.dumps(manifest))
            original=_read_regular_file_at
            def mutate(dir_fd,name,max_bytes,label):
                data=original(dir_fd,name,max_bytes,label)
                if name=="server.py":
                    (root/"late.py").write_text("pass\n")
                return data
            with patch("migrate_runtime._read_regular_file_at",side_effect=mutate):
                with self.assertRaisesRegex(MigrationError,"deployed runtime changed"):
                    verify_deployed(root,selected)

    def test_source_root_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent=Path(temporary);real=parent/"real";real.mkdir()
            linked=parent/"linked";linked.symlink_to(real,target_is_directory=True)
            with self.assertRaisesRegex(MigrationError,"cannot open directory safely"):
                collect_sources(linked)

    def test_selector_parent_symlink_is_rejected_before_execution(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);(root/"deployment").symlink_to(root/"missing")
            with self.assertRaisesRegex(MigrationError,"cannot open directory safely"):
                collect_sources(root)

class DeploymentParityTests(unittest.TestCase):
    def test_exact_bytes_and_manifest_required(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);selected={"server.py":b"pass\n","tool.py":b"x=1\n"}
            for name,data in selected.items():(root/name).write_bytes(data)
            manifest={**EXPECTED_DEPLOYED_VERSIONS,"files":{n:sha256_bytes(v) for n,v in selected.items()}}
            marker=root/"deployment_sha256.json"
            marker.write_text(json.dumps(manifest))
            self.assertEqual(verify_deployed(root,selected),sha256_bytes(marker.read_bytes()))
            (root/"tool.py").write_bytes(b"x=2\n")
            with self.assertRaisesRegex(MigrationError,"deployed file digest mismatch"):verify_deployed(root,selected)
            (root/"tool.py").write_bytes(selected["tool.py"])
            (root/"extra.py").touch()
            with self.assertRaisesRegex(MigrationError,"inventory mismatch"):verify_deployed(root,selected)
            (root/"extra.py").unlink()
            (root/"tool.py").unlink()
            with self.assertRaisesRegex(MigrationError,"inventory mismatch"):verify_deployed(root,selected)
            os.mkfifo(root/"tool.py")
            with self.assertRaisesRegex(MigrationError,"not a regular file"):verify_deployed(root,selected)
            (root/"tool.py").unlink()
            (root/"tool.py").write_bytes(selected["tool.py"])
            manifest["files"]["tool.py"]="0"*64
            marker.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(MigrationError,"manifest does not match"):verify_deployed(root,selected)
            manifest["python"]="0.0.0"
            marker.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(MigrationError,"version stamp changed"):verify_deployed(root,selected)
    def test_reports_all_three_way_drift_classes_without_importing(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            selected={name:b"source" for name in ("source.py","deployed.py","manifest.py","all.py","unrecorded.py")}
            recorded={name:sha256_bytes(data) for name,data in selected.items()}
            recorded["source.py"]=sha256_bytes(b"old")
            recorded["manifest.py"]=sha256_bytes(b"old")
            recorded["all.py"]=sha256_bytes(b"old")
            del recorded["unrecorded.py"]
            actual={**selected,"source.py":b"old","deployed.py":b"modified","all.py":b"third","unrecorded.py":b"modified"}
            for name,data in actual.items():(root/name).write_bytes(data)
            # Extra unadmitted files must not be opened, even when reporting drift.
            os.mkfifo(root/"extra.py")
            (root/"deployment_sha256.json").write_text(json.dumps({**EXPECTED_DEPLOYED_VERSIONS,"files":recorded}))
            with self.assertRaises(MigrationError) as caught:verify_deployed(root,selected)
            message=str(caught.exception)
            for detail in ("inventory mismatch","source differs; deployed matches manifest","source matches manifest",
                           "source matches deployed","all three hashes differ","no manifest entry",
                           "source.py","deployed.py","manifest.py","all.py","unrecorded.py","extra.py"):
                self.assertIn(detail,message)
    def test_malformed_deployment_inventory_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            marker=root/"deployment_sha256.json"
            for value in (None,[],{"../server.py":"a"*64},{"server.py":"not-a-digest"}):
                with self.subTest(value=value):
                    marker.write_text(json.dumps({**EXPECTED_DEPLOYED_VERSIONS,"files":value}))
                    with self.assertRaisesRegex(MigrationError,"invalid deployment manifest file inventory"):
                        verify_deployed(root,{"server.py":b"pass"})
    def test_legacy_selector_is_never_executed(self):
        source=(ROOT/"scripts/migrate_runtime.py").read_text()
        self.assertNotIn('["bash",str(selector)',source)

class RegistrarTests(unittest.TestCase):
    def test_registrar_validation_uses_precompiled_ast_without_file_io(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"server.py").write_text("REGISTRATIONS = [('worker', 'register')]\n")
            (root/"worker.py").write_text("def register(mcp): pass\n")
            sources={name:(root/name).read_bytes() for name in ("server.py","worker.py")}
            parsed=compile_source_bytes(sources)
            with (
                patch("migrate_runtime.EXPECTED_REGISTRATIONS",1),
                patch("migrate_runtime.read_regular_file",side_effect=AssertionError("AST validation must not read files")),
            ):
                self.assertEqual(validate_registrations(parsed),1)

    def test_compile_still_rejects_compile_time_syntax_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"invalid.py").write_text("return 1\n")
            with self.assertRaisesRegex(MigrationError,"syntax check failed for invalid.py"):
                compile_source_bytes({"invalid.py":read_regular_file(root/"invalid.py")})

    def test_literal_table_is_checked_without_running_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"server.py").write_text("REGISTRATIONS: tuple = (('worker', 'register'),)\nraise RuntimeError('not executed')\n")
            (root/"worker.py").write_text("raise RuntimeError('not executed')\ndef register(mcp): pass\n")
            parsed=compile_source_bytes({name:read_regular_file(root/name) for name in ("server.py","worker.py")})
            with patch("migrate_runtime.EXPECTED_REGISTRATIONS",1):
                self.assertEqual(validate_registrations(parsed),1)
    def test_missing_module_or_registrar_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"server.py").write_text("REGISTRATIONS = [('worker', 'register')]\n")
            with patch("migrate_runtime.EXPECTED_REGISTRATIONS",1):
                parsed=compile_source_bytes({"server.py":read_regular_file(root/"server.py")})
                with self.assertRaisesRegex(MigrationError,"missing syntax-checked source"):
                    validate_registrations(parsed)
                (root/"worker.py").write_text("def other(mcp): pass\n")
                parsed=compile_source_bytes({name:read_regular_file(root/name) for name in ("server.py","worker.py")})
                with self.assertRaisesRegex(MigrationError,"missing top-level registrar"):
                    validate_registrations(parsed)
    def test_duplicate_and_nonliteral_table_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"worker.py").write_text("def register(mcp): pass\n")
            with patch("migrate_runtime.EXPECTED_REGISTRATIONS",2):
                for source,error in (
                    ("REGISTRATIONS = [('worker','register'),('worker','register')]","duplicate registrar"),
                    ("REGISTRATIONS = make_table()","invalid literal"),
                    ("REGISTRATIONS = [('worker','register')]","unexpected registrar count"),
                    ("REGISTRATIONS = [('../worker','register'),('worker','register')]","invalid registrar entry"),
                ):
                    with self.subTest(source=source):
                        parsed=compile_source_bytes({"server.py":source.encode(),"worker.py":b"def register(mcp): pass\n"})
                        with self.assertRaisesRegex(MigrationError,error):
                            validate_registrations(parsed)

class MigrationPreflightTests(unittest.TestCase):
    def test_cli_preserves_unresolved_source_and_deployed_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            source_real=root/"source-real";source_real.mkdir()
            deployed_real=root/"deployed-real";deployed_real.mkdir()
            source_link=root/"source-link";source_link.symlink_to(source_real,target_is_directory=True)
            deployed_link=root/"deployed-link";deployed_link.symlink_to(deployed_real,target_is_directory=True)
            argv=["migrate_runtime.py","--check","--source-root",str(source_link),"--deployed-root",str(deployed_link)]
            with patch("migrate_runtime.sys.argv",argv),patch("migrate_runtime.migrate",return_value=0) as call:
                self.assertEqual(migration_main(),0)
            self.assertEqual(call.call_args.args[0],source_link)
            self.assertEqual(call.call_args.kwargs["deployed"],deployed_link)

    def test_read_only_check_qualifies_without_copying(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);source=root/"source"
            server=b"print('mcp')\n"
            lock=b"mcp==1.30.0\n"
            metadata={"server_sha256":sha256_bytes(server),"source_runtime_freeze_sha256":sha256_bytes(lock),"selected_candidate_inputs":[]}
            with patch("migrate_runtime.load_product_lock",return_value=b"product-lock\n"):
                with patch("migrate_runtime.collect_sources",return_value=({"server.py":server},metadata,lock)):
                    with patch("migrate_runtime.check_runtime_toolchain") as toolchain:
                        parsed=object()
                        with patch("migrate_runtime.compile_source_bytes",return_value=parsed) as compile_check, \
                             patch("migrate_runtime.validate_registrations",return_value=38) as registry_check:
                            with patch("migrate_runtime.scan_secrets") as secret_check:
                                with patch("migrate_runtime.verify_deployed",return_value="a"*64):
                                    stdout=StringIO()
                                    with redirect_stdout(stdout):
                                        result=migrate(source,deployed=root/"deployed")
            self.assertEqual(result,0)
            self.assertIn("READ-ONLY CHECK PASS",stdout.getvalue())
            self.assertNotIn("CANDIDATE STAGE PASS",stdout.getvalue())
            toolchain.assert_called_once()
            compile_check.assert_called_once_with({"server.py":server})
            registry_check.assert_called_once()
            self.assertIs(registry_check.call_args.args[0],parsed)
            secret_check.assert_called_once()
            self.assertFalse(secret_check.call_args.args[0].exists(),"--check must remove its temporary snapshot")
            self.assertFalse((root/"runtime").exists())
            self.assertFalse((root/".venv").exists())
    def test_stage_reuses_exact_scanned_manifest_and_payload(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);output=root/"migration";output.mkdir()
            server=b"pass\n";lock=b"locked\n"
            metadata={"server_sha256":sha256_bytes(server),"source_runtime_freeze_sha256":sha256_bytes(lock),"selected_candidate_inputs":[]}
            scanned={}
            scan_paths=[]
            def scan(path):
                scan_paths.append(path)
                scanned.update({p.name:p.read_bytes() for p in path.iterdir()})
            with patch("migrate_runtime.collect_sources",return_value=({"server.py":server},metadata,lock)), \
                 patch("migrate_runtime.load_product_lock",return_value=b"product-lock\n"), \
                 patch("migrate_runtime.check_runtime_toolchain"), patch("migrate_runtime.validate_registrations",return_value=38), patch("migrate_runtime.scan_secrets",side_effect=scan), \
                 patch("migrate_runtime.read_regular_file",side_effect=AssertionError("staged manifest digest is already verified")):
                with patch("migrate_runtime.verify_deployed",return_value="a"*64):
                    stdout=StringIO()
                    with redirect_stdout(stdout):
                        self.assertEqual(migrate(root/"source",deployed=root/"deployed",output=output),0)
            self.assertIn("CANDIDATE STAGE PASS",stdout.getvalue())
            self.assertNotIn("READ-ONLY CHECK PASS",stdout.getvalue())
            candidate,=output.iterdir()
            self.assertEqual(scan_paths,[candidate],"--stage must scan the final inactive candidate, not a duplicate temp snapshot")
            self.assertEqual(scanned,{p.name:p.read_bytes() for p in candidate.iterdir()})
            self.assertEqual((candidate/"requirements.lock").read_bytes(),b"product-lock\n")
    def test_stage_gitleaks_failure_removes_only_new_candidate(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);output=root/"migration";output.mkdir()
            existing=output/"existing";existing.write_text("keep")
            server=b"pass\n";lock=b"locked\n"
            metadata={"server_sha256":sha256_bytes(server),"source_runtime_freeze_sha256":sha256_bytes(lock),"selected_candidate_inputs":[]}
            with patch("migrate_runtime.collect_sources",return_value=({"server.py":server},metadata,lock)), \
                 patch("migrate_runtime.load_product_lock",return_value=b"product-lock\n"), \
                 patch("migrate_runtime.check_runtime_toolchain"), \
                 patch("migrate_runtime.compile_source_bytes",return_value=object()), \
                 patch("migrate_runtime.validate_registrations",return_value=38), \
                 patch("migrate_runtime.scan_secrets",side_effect=MigrationError("secret detected")), \
                 patch("migrate_runtime.verify_deployed",return_value="a"*64):
                with self.assertRaisesRegex(MigrationError,"secret detected"):
                    migrate(root/"source",deployed=root/"deployed",output=output)
            self.assertEqual(list(output.iterdir()),[existing])
            self.assertEqual(existing.read_text(),"keep")

    def test_snapshot_writer_pins_directory_and_verifies_each_file_once(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            files={"server.py":b"pass\n","requirements.lock":b"locked\n"}
            original=_read_regular_file_at
            with patch("migrate_runtime._open_directory",wraps=_open_directory) as opened:
                with patch("migrate_runtime._read_regular_file_at",wraps=original) as reads:
                    target=stage_snapshot(root,files,{"schema_version":1})
            opened.assert_called_once_with(target)
            names=[call.args[1] for call in reads.call_args_list]
            self.assertEqual(names,["requirements.lock","server.py","SOURCE-MANIFEST.json"])
            for name,data in files.items():
                self.assertEqual((target/name).read_bytes(),data)

    def test_stage_refuses_changed_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            with self.assertRaisesRegex(MigrationError,"preflight manifest differs"):
                stage_snapshot(root,{"server.py":b"pass\n"},{},manifest=b"{}")
            self.assertFalse(list(root.iterdir()))
    def test_uses_running_interpreter_not_external_uv_or_python(self):
        with patch("migrate_runtime.sys.version_info",(3,12,16)), patch("migrate_runtime.subprocess.run") as run:
            check_runtime_toolchain()
            run.assert_not_called()
        with patch("migrate_runtime.sys.version_info",(3,13,0)):
            with self.assertRaisesRegex(MigrationError,"Python 3.12"):check_runtime_toolchain()
    def test_selected_server_must_match_pinned_bytes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);server=b"original";lock=b"lock"
            metadata={"server_sha256":sha256_bytes(server),"source_runtime_freeze_sha256":sha256_bytes(lock),"selected_candidate_inputs":[]}
            with patch("migrate_runtime.collect_sources",return_value=({"server.py":b"changed"},metadata,lock)):
                with self.assertRaisesRegex(MigrationError,"selected server identity"):
                    migrate(root/"source",deployed=root/"deployed")
    def test_inactive_snapshot_contains_exact_bytes_and_preserves_existing(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);existing=root/"existing";existing.write_text("keep")
            files={"server.py":b"pass\n","requirements.lock":b"locked\n"}
            first=stage_snapshot(root,files,{"schema_version":1})
            second=stage_snapshot(root,files,{"schema_version":1})
            self.assertNotEqual(first,second)
            self.assertEqual(existing.read_text(),"keep")
            manifest=json.loads((first/"SOURCE-MANIFEST.json").read_text())
            self.assertEqual(manifest["files"],{name:sha256_bytes(data) for name,data in files.items()})
            for name,data in files.items():self.assertEqual((first/name).read_bytes(),data)
    def test_stage_failure_removes_only_new_candidate(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);existing=root/"existing";existing.write_text("keep")
            with patch("migrate_runtime._read_regular_file_at",return_value=b"changed"):
                with self.assertRaisesRegex(MigrationError,"digest mismatch"):
                    stage_snapshot(root,{"server.py":b"pass"}, {})
            self.assertEqual(list(root.iterdir()),[existing])
    def test_migration_script_has_no_apply_install_or_publish_entrypoints(self):
        source=(ROOT/"scripts"/"migrate_runtime.py").read_text()
        self.assertNotIn("def install_runtime",source)
        self.assertNotIn("def publish_runtime",source)
        self.assertNotIn("def verify_imported_runtime",source)
        self.assertNotIn(".venv",source)

class ProductLockValidationTests(unittest.TestCase):
    def test_hash_lock_is_bound_to_source_freeze_and_application_input(self):
        source=b"mcp==1.30.0\npip==24.0\n"
        application=b"mcp==1.30.0\n"
        lock=(b"mcp==1.30.0 \\\n    --hash=sha256:"+b"a"*64+b"\n"
              b"pywin32==312 ; sys_platform == 'win32' \\\n    --hash=sha256:"+b"b"*64+b"\n")
        with patch("migrate_runtime.EXPECTED_PRODUCT_LOCK_SHA256",sha256_bytes(lock)):
            validate_product_lock(source,application,lock)

    def test_hash_lock_rejects_missing_hashes(self):
        source=b"mcp==1.30.0\npip==24.0\n"
        application=b"mcp==1.30.0\n"
        lock=b"mcp==1.30.0\n"
        with patch("migrate_runtime.EXPECTED_PRODUCT_LOCK_SHA256",sha256_bytes(lock)):
            with self.assertRaisesRegex(MigrationError,"at least one SHA-256 hash"):
                validate_product_lock(source,application,lock)

    def test_hash_lock_rejects_source_pin_drift(self):
        source=b"mcp==1.30.0\npip==24.0\n"
        application=b"mcp==1.31.0\n"
        lock=b"mcp==1.30.0 \\\n    --hash=sha256:"+b"a"*64+b"\n"
        with patch("migrate_runtime.EXPECTED_PRODUCT_LOCK_SHA256",sha256_bytes(lock)):
            with self.assertRaisesRegex(MigrationError,"do not match the deployed source freeze"):
                validate_product_lock(source,application,lock)

    def test_hash_lock_rejects_malformed_hash(self):
        source=b"mcp==1.30.0\npip==24.0\n"
        application=b"mcp==1.30.0\n"
        lock=b"mcp==1.30.0 \\\n    --hash=sha256:bad\n"
        with patch("migrate_runtime.EXPECTED_PRODUCT_LOCK_SHA256",sha256_bytes(lock)):
            with self.assertRaisesRegex(MigrationError,"invalid hash record"):
                validate_product_lock(source,application,lock)


if __name__=="__main__":unittest.main()
