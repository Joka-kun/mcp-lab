import json,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"scripts"))
from qualify_candidate import check_candidate,compare_catalogues,validated_catalogue,main,MigrationError,VerificationError
from migrate_runtime import sha256_bytes,stage_snapshot,EXPECTED_SELECTOR_SHA256,read_json_object,compile_source_bytes,validate_registrations,_read_regular_file_at
from verify_runtime import CATALOGUE_FORMAT, catalogue_snapshot

class CandidateTests(unittest.TestCase):
    def fixture(self,root):
        files={"server.py":b"REGISTRATIONS = [(\"worker\", \"register\")]\n","worker.py":b"def register(mcp): pass\n","requirements.lock":b"lock\n"}
        metadata={"schema_version":1,"selector_sha256":EXPECTED_SELECTOR_SHA256,
          "server_sha256":sha256_bytes(files["server.py"]),"runtime_requirements_sha256":sha256_bytes(files["requirements.lock"]),
          "imported_python_file_count":2,"deployment_manifest_sha256":"a"*64}
        path=stage_snapshot(root,files,metadata)
        return path,sha256_bytes((path/"SOURCE-MANIFEST.json").read_bytes()),metadata
    def test_candidate_reuses_compiled_asts_for_registrar_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path,digest,m=self.fixture(Path(tmp))
            compiled={}
            def compile_once(sources):
                compiled["asts"]=compile_source_bytes(sources)
                return compiled["asts"]
            with patch("migrate_runtime.EXPECTED_REGISTRATIONS",1), patch.multiple("qualify_candidate",
                EXPECTED_IMPORTED_PYTHON_FILES=2,CANDIDATES=("worker.py",),
                EXPECTED_SERVER_SHA256=m["server_sha256"],EXPECTED_PRODUCT_LOCK_SHA256=m["runtime_requirements_sha256"]), \
                 patch("qualify_candidate.compile_source_bytes",side_effect=compile_once) as compile_check, \
                 patch("qualify_candidate.validate_registrations",wraps=validate_registrations) as validate_check:
                check_candidate(path,digest)
            compile_check.assert_called_once()
            self.assertIs(validate_check.call_args.args[1],compiled["asts"])

    def test_candidate_rejects_symlinked_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            path,digest,m=self.fixture(Path(tmp));linked=Path(tmp)/"linked"
            linked.symlink_to(path,target_is_directory=True)
            with patch("migrate_runtime.EXPECTED_REGISTRATIONS",1), patch.multiple("qualify_candidate",
                EXPECTED_IMPORTED_PYTHON_FILES=2,CANDIDATES=("worker.py",),
                EXPECTED_SERVER_SHA256=m["server_sha256"],EXPECTED_PRODUCT_LOCK_SHA256=m["runtime_requirements_sha256"]):
                with self.assertRaisesRegex(MigrationError,"invalid candidate directory"):
                    check_candidate(linked,digest)

    def test_candidate_directory_change_during_verification_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path,digest,m=self.fixture(Path(tmp));original=_read_regular_file_at
            def mutate(dir_fd,name,max_bytes,label):
                data=original(dir_fd,name,max_bytes,label)
                if name=="server.py":(path/"late.py").write_text("pass\n")
                return data
            with patch("migrate_runtime.EXPECTED_REGISTRATIONS",1), patch.multiple("qualify_candidate",
                EXPECTED_IMPORTED_PYTHON_FILES=2,CANDIDATES=("worker.py",),
                EXPECTED_SERVER_SHA256=m["server_sha256"],EXPECTED_PRODUCT_LOCK_SHA256=m["runtime_requirements_sha256"]), \
                 patch("qualify_candidate._read_regular_file_at",side_effect=mutate):
                with self.assertRaisesRegex(MigrationError,"candidate directory changed"):
                    check_candidate(path,digest)

    def test_candidate_reuses_compiled_asts_for_registrar_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path,digest,m=self.fixture(Path(tmp))
            parsed=compile_sources(path)
            with patch("migrate_runtime.EXPECTED_REGISTRATIONS",1), patch.multiple("qualify_candidate",
                EXPECTED_IMPORTED_PYTHON_FILES=2,CANDIDATES=("worker.py",),
                EXPECTED_SERVER_SHA256=m["server_sha256"],EXPECTED_PRODUCT_LOCK_SHA256=m["runtime_requirements_sha256"]), \
                 patch("qualify_candidate.compile_sources",return_value=parsed) as compile_check, \
                 patch("qualify_candidate.validate_registrations",wraps=validate_registrations) as validate_check:
                check_candidate(path,digest)
            compile_check.assert_called_once_with(path)
            self.assertIs(validate_check.call_args.args[1],parsed)

    def test_exact_snapshot_and_tamper(self):
        with tempfile.TemporaryDirectory() as tmp:
            path,digest,m=self.fixture(Path(tmp))
            with patch("migrate_runtime.EXPECTED_REGISTRATIONS",1), patch.multiple("qualify_candidate",EXPECTED_IMPORTED_PYTHON_FILES=2,CANDIDATES=("worker.py",),
              EXPECTED_SERVER_SHA256=m["server_sha256"],EXPECTED_PRODUCT_LOCK_SHA256=m["runtime_requirements_sha256"]):
                check_candidate(path,digest)
                (path/"server.py").write_text("changed")
                with self.assertRaisesRegex(MigrationError,"file digest mismatch"):check_candidate(path,digest)
    def test_extra_file_and_bad_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            path,digest,m=self.fixture(Path(tmp))
            with patch("migrate_runtime.EXPECTED_REGISTRATIONS",1), patch.multiple("qualify_candidate",EXPECTED_IMPORTED_PYTHON_FILES=2,CANDIDATES=("worker.py",),
              EXPECTED_SERVER_SHA256=m["server_sha256"],EXPECTED_PRODUCT_LOCK_SHA256=m["runtime_requirements_sha256"]):
                with self.assertRaisesRegex(MigrationError,"manifest digest mismatch"):check_candidate(path,"0"*64)
                (path/"extra.py").write_text("pass")
                with self.assertRaisesRegex(MigrationError,"unexpected or missing"):check_candidate(path,digest)
    def test_deployment_digest_and_required_candidates_are_mandatory(self):
        with tempfile.TemporaryDirectory() as tmp:
            path,digest,m=self.fixture(Path(tmp))
            with patch("migrate_runtime.EXPECTED_REGISTRATIONS",1), patch.multiple("qualify_candidate",EXPECTED_IMPORTED_PYTHON_FILES=2,
              EXPECTED_SERVER_SHA256=m["server_sha256"],EXPECTED_PRODUCT_LOCK_SHA256=m["runtime_requirements_sha256"],CANDIDATES=("missing.py",)):
                with self.assertRaisesRegex(MigrationError,"selector-required"):check_candidate(path,digest)
                manifest=path/"SOURCE-MANIFEST.json"
                data=json.loads(manifest.read_bytes());del data["deployment_manifest_sha256"]
                manifest.write_text(json.dumps(data))
                with self.assertRaisesRegex(MigrationError,"deployment parity digest"):
                    check_candidate(path,sha256_bytes(manifest.read_bytes()))
    def test_strict_json_is_shared(self):
        for raw in (b'{"x":1,"x":2}',b'{"x":NaN}',b'[]'):
            with self.subTest(raw=raw),self.assertRaises(MigrationError):read_json_object(raw)
    def test_invalid_baseline_does_not_start_runtime(self):
        import io
        with patch("qualify_candidate.check_candidate"), patch("qualify_candidate.verify") as verify, \
             patch("qualify_candidate.sys.argv",["qualify_candidate.py","verify","/candidate","a"*64,"--image-id","sha256:"+"b"*64]), \
             patch("qualify_candidate.sys.stdin",io.TextIOWrapper(io.BytesIO(b'{}'))), \
             patch("qualify_candidate.sys.stderr",io.StringIO()):
            self.assertEqual(main(),1)
            verify.assert_not_called()
    def test_catalogue_schema_drift_at_same_count_is_rejected(self):
        rows,digest=catalogue_snapshot([{"name":f"tool_{i}","description":"","inputSchema":{"type":"object"}} for i in range(41)])
        baseline={"status":"PASS","catalogue_format":CATALOGUE_FORMAT,"tools_called":0,"tool_count":41,"catalogue":rows,"catalogue_sha256":digest}
        def report(rows):
            normalized,digest=catalogue_snapshot(rows)
            return {**baseline,"catalogue":rows,"tool_count":len(normalized),"catalogue_sha256":digest}
        reference=validated_catalogue(baseline,"baseline")
        self.assertEqual(compare_catalogues(reference,report(list(reversed(rows)))),digest)
        changed=json.loads(json.dumps(rows));changed[0]["inputSchema"]["properties"]={"x":{"type":"string"}}
        with self.assertRaisesRegex(VerificationError,"changed"):compare_catalogues(reference,report(changed))
        with self.assertRaisesRegex(VerificationError,"baseline"):validated_catalogue({**baseline,"catalogue_sha256":"0"*64},"baseline")
        for field,value in (("outputSchema",{"type":"object"}),("annotations",{"readOnlyHint":True})):
            changed=json.loads(json.dumps(rows));changed[0][field]=value
            with self.subTest(field=field),self.assertRaisesRegex(VerificationError,"changed"):
                compare_catalogues(reference,report(changed))
        with self.assertRaisesRegex(VerificationError,"format mismatch"):
            validated_catalogue({**baseline,"catalogue_format":1},"baseline")
        for field,value in (("tools_called",False),("status","HOLD"),("tool_count",42),("catalogue_sha256","0"*64)):
            with self.subTest(field=field),self.assertRaisesRegex(VerificationError,"candidate"):
                compare_catalogues(reference,{**report(rows),field:value})
