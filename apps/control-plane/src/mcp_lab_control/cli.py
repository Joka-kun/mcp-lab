"""Minimal operator CLI: one MCP server, official tunnel-client, standard MCP agents."""
from __future__ import annotations
import argparse,getpass,json,os,shlex,shutil,subprocess,sys
from pathlib import Path, PurePosixPath
from typing import Sequence
from .config import (ConfigError,MCPConfig,default_config_path,default_secret_path,default_server_command,
 load_config,load_optional_config,load_server_config,resolve_executable,save_config,validate_api_key_ref,validate_secret_available,
 validate_server_command,validate_tunnel_id,write_secret,server_environment)

ROOT=Path(os.environ.get("MCP_LAB_ROOT",str(Path(__file__).resolve().parents[4]))).resolve()

def _load_server_config(args):
    return load_server_config(args.config,ROOT)

def _config(args):
    config=load_config(args.config)
    if not config.tunnel_id or not config.api_key_ref:
        raise ConfigError("OpenAI tunnel is not configured; run mcp-lab setup --tunnel-id ...")
    validate_secret_available(config.api_key_ref)
    return config

def _resolve_tunnel_client():
    configured=os.environ.get("MCP_LAB_TUNNEL_CLIENT")
    binary=configured or shutil.which("tunnel-client")
    if not binary:raise ConfigError("tunnel-client is not installed in the MCP Lab container")
    path=Path(binary).expanduser()
    if not path.is_file() or not os.access(path,os.X_OK):
        raise ConfigError(f"tunnel-client executable is missing or not executable: {path}")
    return str(path.resolve())

def _tunnel_argv(config,action,extra=()):
    binary=_resolve_tunnel_client()
    if not config.tunnel_id or not config.api_key_ref:raise ConfigError("Tunnel ID and Runtime API Key reference are required")
    command=[binary,action,"--control-plane.tunnel-id",config.tunnel_id,
        "--control-plane.api-key",config.api_key_ref,"--mcp.command",shlex.join(config.server_command)]
    if action=="run":command.extend(["--health.listen-addr","127.0.0.1:8080"])
    command.extend(extra)
    return command

def _setup(args):
    tunnel_id=validate_tunnel_id(args.tunnel_id or input("Tunnel ID: ").strip())
    config_path=Path(args.config or default_config_path()).expanduser()
    existing=load_optional_config(config_path)
    if existing and existing.tunnel_id and not args.force:
        raise ConfigError(f"tunnel config already exists: {config_path}; use --force to replace it")
    if args.server_command:server_command=validate_server_command(shlex.split(args.server_command))
    elif existing:server_command=existing.server_command
    else:server_command=default_server_command(ROOT)
    resolve_executable(server_command)
    if args.api_key_ref:
        key_ref=validate_api_key_ref(args.api_key_ref);validate_secret_available(key_ref)
    else:
        secret_path=default_secret_path()
        if secret_path.exists() and not args.replace_key:
            key_ref="file:"+str(secret_path);validate_secret_available(key_ref)
        else:
            secret=getpass.getpass("Runtime API Key (hidden): ")
            confirm=getpass.getpass("Repeat Runtime API Key: ")
            if secret!=confirm:raise ConfigError("API keys do not match")
            write_secret(secret,secret_path,replace=args.replace_key);key_ref="file:"+str(secret_path)
    saved=save_config(MCPConfig(tunnel_id,key_ref,server_command),config_path)
    print(f"CONFIG CREATED: {saved}")
    print(f"Tunnel ID: {tunnel_id}")
    print(f"Runtime API Key reference: {key_ref}")
    print("The key itself is stored locally and was not written to config or Git.")
    print("Next: ./bin/mcp-lab tunnel doctor");return 0

def _config_show(args):
    print(json.dumps(load_config(args.config).as_dict(),indent=2,sort_keys=True));return 0

def _config_validate(args):
    config=_load_server_config(args);executable=resolve_executable(config.server_command)
    if config.tunnel_id and config.api_key_ref:
        validate_secret_available(config.api_key_ref)
        print(f"CONFIG PASS tunnel_id={config.tunnel_id} server={executable} api_key_ref={config.api_key_ref}")
    else:print(f"CONFIG PASS server_only=true server={executable}; OpenAI tunnel not configured")
    return 0

def _config_tunnel_id(args):
    config=_config(args)
    print(config.tunnel_id)
    return 0

def _tunnel_doctor(args):
    return subprocess.run(_tunnel_argv(_config(args),"doctor",("--explain",)),cwd=ROOT,check=False).returncode

def _tunnel_run(args):
    config=_config(args)
    command=_tunnel_argv(config,"run")
    # Compose init forwards termination directly to the real process.
    os.chdir(ROOT)
    os.execv(command[0],command)

def _require_agent_context():
    if os.environ.get("MCP_LAB_SECRET_PATH") or Path("/run/secrets/runtime-api-key").exists():
        raise ConfigError("server execution and verification require the agent container without the tunnel secret")

def _server_run(args):
    _require_agent_context()
    config=_load_server_config(args)
    command=(resolve_executable(config.server_command),*config.server_command[1:])
    redacted={config.api_key_ref[4:]} if config.api_key_ref and config.api_key_ref.startswith("env:") else set()
    os.chdir(ROOT)
    os.execve(command[0],command,server_environment(redacted))

def _verify_server_command(command,api_key_ref=None):
    script=ROOT/"scripts"/"verify_runtime.py"
    if not script.is_file():raise ConfigError("runtime verifier is missing from the container image")
    arguments=[sys.executable,str(script),"--command-json",json.dumps(list(command)),"--timeout","30"]
    if api_key_ref and api_key_ref.startswith("env:"):
        arguments.extend(["--redact-env",api_key_ref[4:]])
    return subprocess.run(arguments,cwd=ROOT,check=False).returncode

def _server_set(args):
    _require_agent_context()
    path=Path(args.config or default_config_path()).expanduser()
    config=load_optional_config(path)
    tunnel_id=config.tunnel_id if config else None
    api_key_ref=config.api_key_ref if config else None
    requested=validate_server_command(shlex.split(args.command))
    command=(resolve_executable(requested),*requested[1:])
    print("VERIFYING candidate MCP server (initialize + tools/list; no tools are called)...")
    if _verify_server_command(command,api_key_ref)!=0:
        raise ConfigError("candidate MCP server failed verification; the existing server binding was not changed")
    saved=save_config(MCPConfig(tunnel_id,api_key_ref,command),path)
    print(f"SERVER BINDING UPDATED: {saved}")
    print(f"Verified server: {command[0]}")
    print("Tunnel ID and Runtime API Key reference are unchanged.")
    print("Restart the project tunnel with ./bin/mcp-lab tunnel restart.")
    return 0

def _agent_config(args):
    if args.ssh_target:
        target=args.ssh_target
        unsafe=set("'\"$;&|<>/\\\x00\r\n")|{chr(96)}
        if not target or target.startswith("-") or any(ch.isspace() or ch in unsafe for ch in target):
            raise ConfigError("SSH target must be a plain user@host or host value")
        if not args.remote_root:
            raise ConfigError("--remote-root is required with --ssh-target; the local repository path is not a remote path")
        remote_root=PurePosixPath(args.remote_root)
        if not remote_root.is_absolute() or ".." in remote_root.parts or any(ch in args.remote_root for ch in "\x00\r\n"):
            raise ConfigError("--remote-root must be a clean absolute POSIX path")
        remote_binary=str(remote_root/"bin"/"mcp-lab")
        remote_command="exec "+shlex.join([remote_binary,"server","run"])
        command="ssh"
        arguments=["-T","-o","BatchMode=yes","-o","StrictHostKeyChecking=yes",target,remote_command]
    else:
        if args.remote_root:
            raise ConfigError("--remote-root requires --ssh-target")
        resolve_executable(_load_server_config(args).server_command)
        host_root=os.environ.get("MCP_LAB_HOST_PROJECT_ROOT")
        project_name=os.environ.get("MCP_LAB_PROJECT_NAME")
        if not host_root or not project_name:
            raise ConfigError("run agent config through the project-local bin/mcp-lab launcher")
        host_path=Path(host_root)
        command=str(host_path/"bin"/"mcp-lab")
        arguments=["server","run"]
    print(json.dumps({"mcpServers":{"mcp-lab":{"command":command,"args":arguments}}},indent=2));return 0

def _verify(args):
    _require_agent_context()
    script=ROOT/"scripts"/"verify_runtime.py"
    if not script.is_file():raise ConfigError("runtime verifier is missing from the container image")
    command=[sys.executable,str(script),"--config",str(args.config)]
    if args.expected_count is not None:command.extend(["--expected-count",str(args.expected_count)])
    if args.include_catalogue:command.append("--include-catalogue")
    command.extend(["--timeout",str(args.timeout)])
    return subprocess.run(command,cwd=ROOT,check=False).returncode

def _status(args):
    print(f"Repository: {ROOT}")
    print(f"MCP Core: {'present' if (ROOT/'runtime/server.py').is_file() else 'not installed'}")
    print(f"Profile: {os.environ.get('MCP_LAB_PROFILE', 'core')}")
    print(f"Config: {Path(args.config or default_config_path()).expanduser()}")
    try:binary=_resolve_tunnel_client()
    except ConfigError:binary=None
    if binary:
        result=subprocess.run([binary,"--version"],capture_output=True,text=True,check=False)
        print(f"tunnel-client: {(result.stdout or result.stderr).strip()} ({binary})")
    else:print("tunnel-client: not found in container")
    config_path=Path(args.config or default_config_path()).expanduser()
    config=load_optional_config(config_path)
    if config is not None:
        print(f"Server command: {shlex.join(config.server_command)}")
        if config.tunnel_id:print(f"Tunnel ID: {config.tunnel_id}")
        else:print("Tunnel: not configured")
        if config.api_key_ref:print(f"Runtime API Key reference: {config.api_key_ref}")
    return 0


def _developer_status(args):
    manifest_path = Path(os.environ.get(
        "MCP_LAB_DEVELOPER_MANIFEST",
        "/opt/mcp-lab/developer/developer-ecosystem.lock.json",
    ))
    if not manifest_path.is_file():
        raise ConfigError(
            "Developer profile manifest is missing; build it with ./bin/mcp-lab install --profile developer"
        )
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"cannot read Developer profile manifest: {exc}") from exc
    if manifest.get("product") != "MCP Lab" or manifest.get("profile") != "developer":
        raise ConfigError("Developer profile manifest has an unexpected product or profile")
    components = manifest.get("components")
    if not isinstance(components, list):
        raise ConfigError("Developer profile manifest has no component list")

    native = []
    agent_plugins = []
    environment = {
        "PATH": os.environ.get("PATH", "/opt/mcp-lab/developer/bin:/usr/local/bin:/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
        "XDG_CONFIG_HOME": os.environ.get("XDG_CONFIG_HOME", "/tmp/config"),
        "XDG_DATA_HOME": os.environ.get("XDG_DATA_HOME", "/tmp/data"),
        "XDG_STATE_HOME": os.environ.get("XDG_STATE_HOME", "/tmp/state"),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
    }
    for component in components:
        if not isinstance(component, dict):
            raise ConfigError("Developer profile manifest contains an invalid component")
        component_id = component.get("id")
        version = component.get("version")
        delivery = component.get("delivery")
        if not isinstance(delivery, dict):
            raise ConfigError(f"{component_id}: missing delivery metadata")
        kind = delivery.get("kind")
        if kind == "agent_plugin":
            agent_plugins.append({
                "id": component_id,
                "version": version,
                "state": "agent-managed-not-checked",
                "install_scope": delivery.get("install_scope"),
            })
            continue
        if kind != "native_binary":
            raise ConfigError(f"{component_id}: unsupported Developer delivery kind {kind!r}")
        executable = delivery.get("executable")
        argv = delivery.get("verification_argv")
        if not isinstance(executable, str) or not executable or not isinstance(argv, list) or not argv or argv[0] != executable:
            raise ConfigError(f"{component_id}: invalid native verification command")
        binary = shutil.which(executable)
        state = "missing"
        detail = None
        if binary:
            try:
                result = subprocess.run(
                    [binary, *argv[1:]],
                    cwd=ROOT,
                    env=environment,
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                output = (result.stdout or "") + "\n" + (result.stderr or "")
                if result.returncode == 0 and isinstance(version, str) and version in output:
                    state = "ready"
                elif result.returncode != 0:
                    state = "verification-failed"
                    detail = f"version command exited {result.returncode}"
                else:
                    state = "version-mismatch"
                    detail = "reported version does not match the pinned version"
            except (OSError, subprocess.TimeoutExpired) as exc:
                state = "verification-failed"
                detail = str(exc)
        native.append({
            "id": component_id,
            "version": version,
            "executable": executable,
            "path": binary,
            "state": state,
            "detail": detail,
        })

    native_ready = bool(native) and all(item["state"] == "ready" for item in native)
    report = {
        "product": "MCP Lab",
        "profile": "developer",
        "profile_image_status": "ready" if native_ready else "incomplete",
        "project_root": str(ROOT),
        "native_tools": native,
        "agent_plugins": agent_plugins,
        "agent_plugin_status": "requires-native-manager-check" if agent_plugins else "none",
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    if args.developer_action == "verify" and not native_ready:
        return 1
    return 0


def _parser():
    parser=argparse.ArgumentParser(prog="mcp-lab",description="MCP Lab operator CLI")
    parser.add_argument("--config",type=Path,default=default_config_path(),help="project-local MCP Lab config")
    sub=parser.add_subparsers(dest="command",required=True)
    setup=sub.add_parser("setup",help="store Tunnel ID and Runtime API Key reference")
    setup.add_argument("--tunnel-id");setup.add_argument("--api-key-ref");setup.add_argument("--server-command")
    setup.add_argument("--replace-key",action="store_true");setup.add_argument("--force",action="store_true")
    setup.set_defaults(handler=_setup)
    config_cmd=sub.add_parser("config",help="inspect local MCP Lab configuration")
    config_sub=config_cmd.add_subparsers(dest="config_action",required=True)
    config_show=config_sub.add_parser("show");config_show.set_defaults(handler=_config_show)
    config_validate=config_sub.add_parser("validate");config_validate.set_defaults(handler=_config_validate)
    config_id=config_sub.add_parser("tunnel-id");config_id.set_defaults(handler=_config_tunnel_id)
    tunnel=sub.add_parser("tunnel",help="run or diagnose the official OpenAI tunnel-client")
    tunnel_sub=tunnel.add_subparsers(dest="tunnel_action",required=True)
    doctor=tunnel_sub.add_parser("doctor");doctor.set_defaults(handler=_tunnel_doctor)
    run=tunnel_sub.add_parser("run");run.set_defaults(handler=_tunnel_run)
    server=sub.add_parser("server",help="select or run the canonical MCP server")
    server_sub=server.add_subparsers(dest="server_action",required=True)
    server_run=server_sub.add_parser("run");server_run.set_defaults(handler=_server_run)
    server_set=server_sub.add_parser("set");server_set.add_argument("--command",required=True);server_set.set_defaults(handler=_server_set)
    agent=sub.add_parser("agent",help="generate a standard MCP client config")
    agent_sub=agent.add_subparsers(dest="agent_action",required=True)
    agent_config=agent_sub.add_parser("config");agent_config.add_argument("--ssh-target");agent_config.add_argument("--remote-root")
    agent_config.set_defaults(handler=_agent_config)
    verify=sub.add_parser("verify",help="run read-only MCP initialize/tools/list checks")
    verify.add_argument("--expected-count",type=int,help="optional exact tool count (0–4096)")
    verify.add_argument("--include-catalogue",action="store_true")
    verify.add_argument("--timeout",type=float,default=30.0);verify.set_defaults(handler=_verify)
    developer=sub.add_parser("developer",help="inspect the installed Developer profile")
    developer_sub=developer.add_subparsers(dest="developer_action",required=True)
    for action in ("status","verify"):
        command=developer_sub.add_parser(action)
        command.set_defaults(handler=_developer_status,developer_action=action)
    status=sub.add_parser("status",help="show project-local MCP Lab configuration and toolchain")
    status.set_defaults(handler=_status)
    return parser

def main(argv:Sequence[str]|None=None)->int:
    if os.environ.get("MCP_LAB_IN_CONTAINER")!="1":
        print("Run MCP Lab through ./bin/mcp-lab; direct host execution is disabled.",file=sys.stderr)
        return 2
    args=_parser().parse_args(argv)
    try:return int(args.handler(args))
    except (ConfigError,OSError,subprocess.CalledProcessError,ValueError) as exc:
        print(f"mcp-lab: {exc}",file=sys.stderr);return 1

if __name__=="__main__":raise SystemExit(main())
