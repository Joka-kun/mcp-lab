#!/usr/bin/env python3
"""Read-only MCP initialize/tools/list acceptance check for the selected server."""
from __future__ import annotations
import argparse,asyncio,hashlib,json,os,sys
from pathlib import Path
from typing import Any

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"apps"/"control-plane"/"src"))
from mcp_lab_control.config import default_config_path,default_server_command,load_config,validate_server_command,resolve_executable

CATALOGUE_VERSION=2

class VerificationError(RuntimeError):pass

def command_from_json(raw:str)->tuple[str,...]:
    try:value=json.loads(raw)
    except json.JSONDecodeError as exc:raise VerificationError("server command must be a JSON argv array") from exc
    try:command=validate_server_command(value);executable=resolve_executable(command)
    except ValueError as exc:raise VerificationError(str(exc)) from exc
    return (executable,*command[1:])

def _field(tool:Any,name:str):
    if isinstance(tool,dict):return tool.get(name)
    return getattr(tool,name,None)

def catalogue_snapshot(tools:list[Any])->tuple[list[dict[str,Any]],str]:
    rows=[];names=set()
    for tool in tools:
        name=_field(tool,"name")
        description=_field(tool,"description") or ""
        schema=_field(tool,"inputSchema")
        if schema is None:schema=_field(tool,"input_schema")
        if not isinstance(name,str) or not name.strip():raise VerificationError("tools/list contains an empty tool name")
        if name in names:raise VerificationError(f"tools/list contains duplicate tool name: {name}")
        names.add(name)
        if not isinstance(description,str):raise VerificationError(f"tool description is not text: {name}")
        if not isinstance(schema,dict):raise VerificationError(f"tool inputSchema is not an object: {name}")
        if schema.get("type")!="object":raise VerificationError(f"tool inputSchema must declare type=object: {name}")
        if "properties" in schema and not isinstance(schema["properties"],dict):
            raise VerificationError(f"tool inputSchema.properties is not an object: {name}")
        if "required" in schema and not isinstance(schema["required"],list):
            raise VerificationError(f"tool inputSchema.required is not an array: {name}")
        row={"name":name,"description":description,"inputSchema":schema}
        # Preserve advertised output and behavior metadata, using wire aliases.
        for key,alias in (("outputSchema","output_schema"),("annotations","annotations"),("title","title")):
            value=_field(tool,key)
            if value is None and alias!=key:value=_field(tool,alias)
            if value is None:continue
            if hasattr(value,"model_dump"):
                value=value.model_dump(mode="json",by_alias=True,exclude_none=True)
            if key=="title":
                if not isinstance(value,str):raise VerificationError(f"invalid tool title: {name}")
            elif not isinstance(value,dict):
                raise VerificationError(f"invalid tool {key}: {name}")
            row[key]=value
        rows.append(row)
    rows.sort(key=lambda row:row["name"])
    canonical=json.dumps(rows,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode("utf-8")
    return rows,hashlib.sha256(canonical).hexdigest()

async def collect_tools(session,params_factory):
    """Read the entire catalogue; fail closed on cursor loops or unbounded results."""
    tools=[]
    cursor=None
    seen=set()
    for _ in range(128):
        result=await session.list_tools() if cursor is None else await session.list_tools(params=params_factory(cursor=cursor))
        tools.extend(result.tools)
        if len(tools)>4096:raise VerificationError("tools/list exceeds 4096 tools")
        cursor=getattr(result,"nextCursor",None)
        if cursor is None:return tools
        if not isinstance(cursor,str) or cursor in seen:
            raise VerificationError("invalid or repeated tools/list cursor")
        seen.add(cursor)
    raise VerificationError("tools/list exceeds 128 pages")

async def verify(command:tuple[str,...],timeout:float,expected_count:int|None,redacted_env:set[str]|None=None)->dict[str,Any]:
    try:
        from mcp import ClientSession,StdioServerParameters
        from mcp.client.stdio import stdio_client
        from mcp.types import PaginatedRequestParams
    except ImportError as exc:
        raise VerificationError("MCP Python SDK is not installed; run ./bin/mcp-lab install") from exc
    child_env=os.environ.copy()
    for name in (redacted_env or set())|{"MCP_LAB_TUNNEL_CLIENT"}:
        child_env.pop(name,None)
    parameters=StdioServerParameters(
        command=command[0],args=list(command[1:]),env=child_env
    )
    async with stdio_client(parameters) as (read_stream,write_stream):
        async with ClientSession(read_stream,write_stream) as session:
            initialized=await asyncio.wait_for(session.initialize(),timeout=timeout)
            tools=await asyncio.wait_for(collect_tools(session,PaginatedRequestParams),timeout=timeout)
    rows,digest=catalogue_snapshot(tools)
    if expected_count is not None and len(rows)!=expected_count:
        raise VerificationError(f"expected {expected_count} tools, received {len(rows)}")
    server_info=getattr(initialized,"serverInfo",None)
    return {
        "status":"PASS",
        "catalogue_version":CATALOGUE_VERSION,
        "protocol_version":getattr(initialized,"protocolVersion",None),
        "server_name":getattr(server_info,"name",None),
        "server_version":getattr(server_info,"version",None),
        "tool_count":len(rows),
        "catalogue_sha256":digest,
        "tool_names":[row["name"] for row in rows],
        "catalogue":rows,
        "tools_called":0,
    }

def main()->int:
    parser=argparse.ArgumentParser(description="Read-only MCP initialize and tools/list verification")
    parser.add_argument("--config",type=Path,default=default_config_path())
    parser.add_argument("--command-json",help="verify a candidate server argv without changing local configuration")
    parser.add_argument("--redact-env",action="append",default=[],help="remove this environment variable from the child server process")
    parser.add_argument("--include-catalogue",action="store_true",help="include full tool descriptions and input schemas in the JSON report")
    parser.add_argument("--expected-count",type=int,choices=(41,42))
    parser.add_argument("--timeout",type=float,default=30.0)
    args=parser.parse_args()
    try:
        redacted_env=set(args.redact_env)
        if args.command_json:
            command=command_from_json(args.command_json)
        else:
            config_path=args.config.expanduser()
            if config_path.is_file():
                config=load_config(config_path);command=config.server_command
                if config.api_key_ref and config.api_key_ref.startswith("env:"):
                    redacted_env.add(config.api_key_ref[4:])
            else:command=default_server_command(ROOT)
        redacted_env.add("CONTROL_PLANE_API_KEY")
        if args.timeout<=0 or args.timeout>120:raise VerificationError("timeout must be between 0 and 120 seconds")
        result=asyncio.run(verify(command,args.timeout,args.expected_count,redacted_env))
        if not args.include_catalogue:result.pop("catalogue",None)
        print(json.dumps(result,indent=2,ensure_ascii=False))
        return 0
    except (VerificationError,OSError,ValueError,asyncio.TimeoutError) as exc:
        print(f"MCP VERIFY FAIL: {exc}",file=sys.stderr)
        return 1

if __name__=="__main__":raise SystemExit(main())
