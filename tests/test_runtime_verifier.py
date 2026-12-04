import sys,unittest
from pathlib import Path
from types import SimpleNamespace
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"scripts"))
from verify_runtime import VerificationError,catalogue_snapshot,command_from_json

class RuntimeCatalogueTests(unittest.TestCase):
    def test_catalogue_is_sorted_and_hashed_deterministically(self):
        tools=[
            SimpleNamespace(name="zeta",description="Z",inputSchema={"type":"object","properties":{}}),
            SimpleNamespace(name="alpha",description="A",inputSchema={"type":"object","properties":{}})
        ]
        rows,digest=catalogue_snapshot(tools)
        self.assertEqual([row["name"] for row in rows],["alpha","zeta"])
        self.assertEqual(len(digest),64)
        _,same=catalogue_snapshot(list(reversed(tools)))
        self.assertEqual(digest,same)
    def test_duplicate_tool_names_are_rejected(self):
        tool=SimpleNamespace(name="same",description="",inputSchema={"type":"object"})
        with self.assertRaises(VerificationError):catalogue_snapshot([tool,tool])
    def test_invalid_input_schema_is_rejected(self):
        tool=SimpleNamespace(name="bad",description="",inputSchema={"type":"string"})
        with self.assertRaises(VerificationError):catalogue_snapshot([tool])

    def test_command_json_validates_and_normalizes_executable(self):
        command=command_from_json(__import__("json").dumps([sys.executable,"/tmp/server.py"]))
        self.assertEqual(command,(str(Path(sys.executable).resolve()),"/tmp/server.py"))

    def test_command_json_rejects_non_argv_payloads(self):
        for raw in ('{"command":"python"}','[""]','not-json'):
            with self.subTest(raw=raw):
                with self.assertRaises(VerificationError):command_from_json(raw)

if __name__=="__main__":unittest.main()
