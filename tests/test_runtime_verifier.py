import asyncio,contextlib,importlib.metadata,io,os,sys,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"scripts"))
from verify_runtime import VerificationError,catalogue_snapshot,command_from_json,collect_tools,verify,main
from mcp_lab_control.config import MCPConfig,save_config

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
    def test_sdk_wire_fields_survive_roundtrip_and_affect_digest(self):
        class Tool:
            name="sample"
            description="Sample"
            inputSchema={"type":"object"}
            def model_dump(self, **kwargs):
                assert kwargs == {"mode":"json","by_alias":True,"exclude_none":True}
                return {"name":self.name,"description":self.description,"inputSchema":self.inputSchema,
                        "outputSchema":{"type":"object"},"annotations":{"readOnlyHint":True},
                        "_meta":{"example":"synthetic"}}
        rows,digest=catalogue_snapshot([Tool()])
        self.assertEqual(catalogue_snapshot(rows),(rows,digest))
        for field in ("outputSchema","annotations","_meta"):
            with self.subTest(field=field):
                changed=dict(rows[0]);changed.pop(field)
                self.assertNotEqual(catalogue_snapshot([changed])[1],digest)
    def test_false_nontext_description_is_rejected(self):
        with self.assertRaises(VerificationError):
            catalogue_snapshot([{"name":"bad","description":False,"inputSchema":{"type":"object"}}])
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

class VerificationBindingTests(unittest.TestCase):
    def run_main(self,path,root):
        with patch("sys.argv",["verify_runtime.py","--config",str(path)]), \
             patch("verify_runtime.ROOT",root), \
             patch("verify_runtime.verify",new_callable=AsyncMock) as probe, \
             contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            probe.return_value={"status":"PASS","catalogue":[]}
            result=main()
        return result,probe

    def test_only_absent_config_uses_canonical_default(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);(root/"runtime").mkdir()
            (root/"runtime/server.py").write_text("pass")
            path=root/"config.json"
            with patch.dict(os.environ,{"MCP_LAB_PYTHON":sys.executable}):
                code,probe=self.run_main(path,root)
                self.assertEqual(code,0)
                probe.assert_awaited_once()
                self.assertEqual(probe.await_args.args[0],(str(Path(sys.executable).resolve()),str(root/"runtime/server.py")))
                path.mkdir()
                code,probe=self.run_main(path,root)
                self.assertEqual(code,1);probe.assert_not_called()
                path.rmdir();path.symlink_to(root/"missing")
                code,probe=self.run_main(path,root)
                self.assertEqual(code,1);probe.assert_not_called()

    def test_existing_config_selects_exact_command_and_redacts_key(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);path=root/"config.json"
            save_config(MCPConfig("tunnel_0123456789abcdef0123456789abcdef",
                "env:SYNTHETIC_TUNNEL_KEY",(sys.executable,"alternate.py")),path)
            code,probe=self.run_main(path,root)
            self.assertEqual(code,0);probe.assert_awaited_once()
            self.assertEqual(probe.await_args.args[0],(str(Path(sys.executable).resolve()),"alternate.py"))
            self.assertIn("SYNTHETIC_TUNNEL_KEY",probe.await_args.args[3])

class PaginationTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_timeout_fails_before_starting_server(self):
        for timeout in (0,-1,121,float("nan"),float("inf")):
            with self.subTest(timeout=timeout),self.assertRaisesRegex(VerificationError,"timeout must be finite"):
                await verify(("must-not-execute",),timeout,None)
    async def test_invalid_expected_counts_fail_before_starting_server(self):
        for count in (-1, 4097):
            with self.subTest(count=count):
                with self.assertRaisesRegex(VerificationError,"between 0 and 4096"):
                    await verify(("must-not-execute",),30,count)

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

@unittest.skipUnless(os.environ.get("MCP_LAB_SDK_INTEGRATION")=="1","isolated SDK integration job")
class SDKIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_sdk_stdio_pagination_and_environment_redaction(self):
        self.assertEqual(importlib.metadata.version("mcp"),"1.30.0")
        with tempfile.TemporaryDirectory() as temporary:
            fixture=Path(temporary)/"fixture.py"
            fixture.write_text("import json, os, sys\nassert \"CONTROL_PLANE_API_KEY\" not in os.environ\nassert \"MCP_TEST_PRIVATE_ENV\" not in os.environ\nassert \"OPENAI_API_KEY\" not in os.environ\nassert os.environ[\"MCP_TEST_PUBLIC_ENV\"] == \"fixture\"\nfor line in sys.stdin:\n    message = json.loads(line)\n    method = message.get(\"method\")\n    if method == \"notifications/initialized\":\n        continue\n    if method == \"initialize\":\n        result = {\"protocolVersion\": message[\"params\"][\"protocolVersion\"],\n                  \"capabilities\": {\"tools\": {}},\n                  \"serverInfo\": {\"name\": \"synthetic-pagination\", \"version\": \"1\"}}\n    elif method == \"tools/list\":\n        cursor = (message.get(\"params\") or {}).get(\"cursor\")\n        if cursor is None:\n            result = {\"tools\": [{\"name\": \"zeta\", \"inputSchema\": {\"type\": \"object\"},\n                                  \"annotations\": {\"readOnlyHint\": True}}], \"nextCursor\": \"opaque+page/2\"}\n        elif cursor == \"opaque+page/2\":\n            result = {\"tools\": [{\"name\": \"alpha\", \"inputSchema\": {\"type\": \"object\"},\n                                  \"outputSchema\": {\"type\": \"object\"}}]}\n        else:\n            raise AssertionError(\"unexpected cursor\")\n    else:\n        raise AssertionError(\"unexpected method: \" + str(method))\n    print(json.dumps({\"jsonrpc\": \"2.0\", \"id\": message[\"id\"], \"result\": result}), flush=True)\n")
            env={"CONTROL_PLANE_API_KEY":"synthetic-private-fixture","MCP_TEST_PRIVATE_ENV":"synthetic-private-fixture","OPENAI_API_KEY":"synthetic-openai-fallback-fixture",
                 "MCP_TEST_PUBLIC_ENV":"fixture"}
            with patch.dict(os.environ,env):
                report=await verify((sys.executable,str(fixture)),15,2,{"MCP_TEST_PRIVATE_ENV","OPENAI_API_KEY"})
            self.assertEqual(report["status"],"PASS")
            self.assertEqual(report["tools_called"],0)
            self.assertEqual(report["tool_names"],["alpha","zeta"])
            self.assertEqual(report["catalogue"][0]["outputSchema"],{"type":"object"})
            self.assertTrue(report["catalogue"][1]["annotations"]["readOnlyHint"])
            self.assertEqual(report["catalogue_sha256"],catalogue_snapshot(report["catalogue"])[1])

if __name__=="__main__":unittest.main()
