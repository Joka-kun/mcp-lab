import json,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"scripts"))
from qualify_candidate import check_candidate,compare_catalogues,MigrationError,VerificationError
from migrate_runtime import sha256_bytes,stage_snapshot,EXPECTED_SELECTOR_SHA256
from verify_runtime import CATALOGUE_FORMAT, catalogue_snapshot

class CandidateTests(unittest.TestCase):
    def fixture(self,root):
        files={"server.py":b"REGISTRATIONS = [(\"worker\", \"register\")]\n","worker.py":b"def register(mcp): pass\n","requirements.lock":b"lock\n"}
        metadata={"schema_version":1,"selector_sha256":EXPECTED_SELECTOR_SHA256,
          "server_sha256":sha256_bytes(files["server.py"]),"runtime_requirements_sha256":sha256_bytes(files["requirements.lock"]),
          "imported_python_file_count":2}
        path=stage_snapshot(root,files,metadata)
        return path,sha256_bytes((path/"SOURCE-MANIFEST.json").read_bytes()),metadata
    def test_exact_snapshot_and_tamper(self):
        with tempfile.TemporaryDirectory() as tmp:
            path,digest,m=self.fixture(Path(tmp))
            with patch("migrate_runtime.EXPECTED_REGISTRATIONS",1), patch.multiple("qualify_candidate",EXPECTED_IMPORTED_PYTHON_FILES=2,
              EXPECTED_SERVER_SHA256=m["server_sha256"],EXPECTED_LOCK_SHA256=m["runtime_requirements_sha256"]):
                check_candidate(path,digest)
                (path/"server.py").write_text("changed")
                with self.assertRaisesRegex(MigrationError,"file digest mismatch"):check_candidate(path,digest)
    def test_extra_file_and_bad_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            path,digest,m=self.fixture(Path(tmp))
            with patch("migrate_runtime.EXPECTED_REGISTRATIONS",1), patch.multiple("qualify_candidate",EXPECTED_IMPORTED_PYTHON_FILES=2,
              EXPECTED_SERVER_SHA256=m["server_sha256"],EXPECTED_LOCK_SHA256=m["runtime_requirements_sha256"]):
                with self.assertRaisesRegex(MigrationError,"manifest digest mismatch"):check_candidate(path,"0"*64)
                (path/"extra.py").write_text("pass")
                with self.assertRaisesRegex(MigrationError,"unexpected or missing"):check_candidate(path,digest)
    def test_catalogue_schema_drift_at_same_count_is_rejected(self):
        rows,digest=catalogue_snapshot([{"name":f"tool_{i}","description":"","inputSchema":{"type":"object"}} for i in range(41)])
        baseline={"status":"PASS","catalogue_format":CATALOGUE_FORMAT,"tools_called":0,"tool_count":41,"catalogue":rows,"catalogue_sha256":digest}
        self.assertEqual(compare_catalogues(baseline,{"catalogue":list(reversed(rows))}),digest)
        changed=json.loads(json.dumps(rows));changed[0]["inputSchema"]["properties"]={"x":{"type":"string"}}
        with self.assertRaisesRegex(VerificationError,"changed"):compare_catalogues(baseline,{"catalogue":changed})
        with self.assertRaisesRegex(VerificationError,"baseline"):compare_catalogues({**baseline,"catalogue_sha256":"0"*64},{"catalogue":rows})
        for field,value in (("outputSchema",{"type":"object"}),("annotations",{"readOnlyHint":True})):
            changed=json.loads(json.dumps(rows));changed[0][field]=value
            with self.subTest(field=field),self.assertRaisesRegex(VerificationError,"changed"):
                compare_catalogues(baseline,{"catalogue":changed})
        with self.assertRaisesRegex(VerificationError,"format mismatch"):
            compare_catalogues({**baseline,"catalogue_format":1},{"catalogue":rows})
