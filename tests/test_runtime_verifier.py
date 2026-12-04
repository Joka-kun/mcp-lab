import asyncio,sys,unittest
from pathlib import Path
from types import SimpleNamespace
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"scripts"))
from verify_runtime import VerificationError,catalogue_snapshot,command_from_json,collect_tools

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
    def test_output_schema_and_annotations_affect_digest(self):
        tool={"name":"example","description":"","inputSchema":{"type":"object"},
              "outputSchema":{"type":"object"},"annotations":{"readOnlyHint":True},"title":"Example"}
        rows,digest=catalogue_snapshot([tool])
        self.assertEqual(rows,[tool])
        for key,value in (("outputSchema",{"type":"object","properties":{"x":{"type":"string"}}}),
                          ("annotations",{"readOnlyHint":False}),("title","Other")):
            with self.subTest(key=key):
                self.assertNotEqual(catalogue_snapshot([{**tool,key:value}])[1],digest)
    def test_sdk_alias_and_annotations_dump(self):
        class Annotations:
            def model_dump(self,**kwargs):
                if kwargs!={"mode":"json","by_alias":True,"exclude_none":True}:
                    raise AssertionError(kwargs)
                return {"readOnlyHint":True}
        tool=SimpleNamespace(name="example",description="",inputSchema={"type":"object"},
                             output_schema={"type":"object"},annotations=Annotations())
        rows,_=catalogue_snapshot([tool])
        self.assertEqual(rows[0]["outputSchema"],{"type":"object"})
        self.assertEqual(rows[0]["annotations"],{"readOnlyHint":True})
    def test_invalid_optional_metadata_fails(self):
        tool={"name":"example","inputSchema":{"type":"object"}}
        for key,value in (("outputSchema",[]),("annotations","bad"),("title",123)):
            with self.subTest(key=key),self.assertRaises(VerificationError):
                catalogue_snapshot([{**tool,key:value}])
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

class PaginationTests(unittest.IsolatedAsyncioTestCase):
    async def test_complete_catalogue_preserves_cursor(self):
        class Session:
            def __init__(self):self.cursors=[]
            async def list_tools(self,params=None):
                cursor=None if params is None else params.cursor
                self.cursors.append(cursor)
                return SimpleNamespace(tools=[cursor],nextCursor="opaque-next" if cursor is None else None)
        session=Session()
        self.assertEqual(await collect_tools(session,SimpleNamespace),[None,"opaque-next"])
        self.assertEqual(session.cursors,[None,"opaque-next"])
    async def test_cursor_loop_fails(self):
        class Session:
            async def list_tools(self,params=None):
                return SimpleNamespace(tools=[],nextCursor="repeat")
        with self.assertRaisesRegex(VerificationError,"repeated"):
            await collect_tools(Session(),SimpleNamespace)
    async def test_page_limit_fails(self):
        class Session:
            async def list_tools(self,params=None):
                return SimpleNamespace(tools=[],nextCursor=str(1 if params is None else int(params.cursor)+1))
        with self.assertRaisesRegex(VerificationError,"128 pages"):
            await collect_tools(Session(),SimpleNamespace)
    async def test_duplicate_across_pages_fails_catalogue(self):
        row={"name":"same","description":"","inputSchema":{"type":"object"}}
        class Session:
            async def list_tools(self,params=None):
                return SimpleNamespace(tools=[row],nextCursor="more" if params is None else None)
        with self.assertRaisesRegex(VerificationError,"duplicate"):
            catalogue_snapshot(await collect_tools(Session(),SimpleNamespace))

if __name__=="__main__":unittest.main()
