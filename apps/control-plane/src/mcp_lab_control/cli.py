"""Minimal operator CLI: one MCP server, official tunnel-client, standard MCP agents."""
from __future__ import annotations
import argparse,getpass,json,os,shlex,shutil,subprocess,sys,tempfile
from pathlib import Path, PurePosixPath
from typing import Sequence
from .config import (ConfigError,MCPConfig,default_config_path,default_secret_path,default_server_command,
 load_config,resolve_executable,save_config,validate_api_key_ref,validate_secret_available,
 validate_server_command,validate_tunnel_id,write_secret)

ROOT=Path(__file__).resolve().parents[4]
SERVICE_NAME="mcp-lab-tunnel.service"

def _load_server_config(args):
    path=Path(args.config or default_config_path()).expanduser()
    if path.is_file():return load_config(path)
    return MCPConfig(None,None,default_server_command(ROOT))

def _config(args):
    config=load_config(args.config)
    if not config.tunnel_id or not config.api_key_ref:
        raise ConfigError("OpenAI tunnel is not configured; run mcp-lab setup --tunnel-id ...")
    validate_secret_available(config.api_key_ref)
    return config

def _resolve_tunnel_client():
    configured=os.environ.get("MCP_LAB_TUNNEL_CLIENT")
    binary=configured or shutil.which("tunnel-client")
    if not binary:raise ConfigError("tunnel-client is not installed or MCP_LAB_TUNNEL_CLIENT is not set")
    path=Path(binary).expanduser()
    if not path.is_file() or not os.access(path,os.X_OK):
        raise ConfigError(f"tunnel-client executable is missing or not executable: {path}")
    return str(path.resolve())

def _tunnel_argv(config,action,extra=()):
    binary=_resolve_tunnel_client()
    if not config.tunnel_id or not config.api_key_ref:raise ConfigError("Tunnel ID and Runtime API Key reference are required")
    return [binary,action,"--control-plane.tunnel-id",config.tunnel_id,
        "--control-plane.api-key",config.api_key_ref,"--mcp.command",shlex.join(config.server_command),*extra]

def _write_text(path,content,mode=0o600):
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    if path.parent.is_symlink() or path.is_symlink():raise ConfigError("refusing to write through a symlink")
    fd,temporary=tempfile.mkstemp(prefix=".mcp-lab-unit-",dir=path.parent)
    try:
        os.fchmod(fd,mode)
        with os.fdopen(fd,"w",encoding="utf-8") as handle:
            handle.write(content);handle.flush();os.fsync(handle.fileno())
        os.replace(temporary,path);os.chmod(path,mode)
    except Exception:
        try:os.unlink(temporary)
        except FileNotFoundError:pass
        raise

def _setup(args):
    tunnel_id=validate_tunnel_id(args.tunnel_id or input("Tunnel ID: ").strip())
    config_path=Path(args.config or default_config_path()).expanduser()
    existing=load_config(config_path) if config_path.is_file() else None
    if existing and existing.tunnel_id and not args.force:
        raise ConfigError(f"tunnel config already exists: {config_path}; use --force to replace it")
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
    if args.server_command:server_command=validate_server_command(shlex.split(args.server_command))
    elif existing:server_command=existing.server_command
    else:server_command=default_server_command(ROOT)
    resolve_executable(server_command)
    saved=save_config(MCPConfig(tunnel_id,key_ref,server_command),config_path)
    print(f"CONFIG CREATED: {saved}")
    print(f"Tunnel ID: {tunnel_id}")
    print(f"Runtime API Key reference: {key_ref}")
    print("The key itself is stored locally and was not written to config or Git.")
    print("Next: mcp-lab tunnel doctor");return 0

def _config_show(args):
    print(json.dumps(load_config(args.config).as_dict(),indent=2,sort_keys=True));return 0

def _config_validate(args):
    config=_load_server_config(args);executable=resolve_executable(config.server_command)
    if config.tunnel_id and config.api_key_ref:
        validate_secret_available(config.api_key_ref)
        print(f"CONFIG PASS tunnel_id={config.tunnel_id} server={executable} api_key_ref={config.api_key_ref}")
    else:print(f"CONFIG PASS server_only=true server={executable}; OpenAI tunnel not configured")
    return 0

def _tunnel_doctor(args):
    return subprocess.run(_tunnel_argv(_config(args),"doctor",("--explain",)),cwd=ROOT,check=False).returncode

def _tunnel_run(args):
    config=_config(args);extra=list(args.extra or ())
    if extra and extra[0]=="--":extra=extra[1:]
    return subprocess.run(_tunnel_argv(config,"run",extra),cwd=ROOT,check=False).returncode

def _server_run(args):
    config=_load_server_config(args)
    return subprocess.run(list(config.server_command),cwd=ROOT,check=False).returncode

def _verify_server_command(command,api_key_ref=None):
    python=ROOT/".venv"/"bin"/"python"
    script=ROOT/"scripts"/"verify_runtime.py"
    if not python.is_file():raise ConfigError("run mcp-lab install before replacing the server")
    arguments=[str(python),str(script),"--command-json",json.dumps(list(command)),"--timeout","30"]
    if api_key_ref and api_key_ref.startswith("env:"):
        arguments.extend(["--redact-env",api_key_ref[4:]])
    return subprocess.run(arguments,cwd=ROOT,check=False).returncode

def _server_set(args):
    path=Path(args.config or default_config_path()).expanduser()
    config=load_config(path) if path.is_file() else MCPConfig(None,None,())
    requested=validate_server_command(shlex.split(args.command))
    command=(resolve_executable(requested),*requested[1:])
    print("VERIFYING candidate MCP server (initialize + tools/list; no tools are called)...")
    if _verify_server_command(command,config.api_key_ref)!=0:
        raise ConfigError("candidate MCP server failed verification; the existing server binding was not changed")
    saved=save_config(MCPConfig(config.tunnel_id,config.api_key_ref,command),path)
    print(f"SERVER BINDING UPDATED: {saved}")
    print(f"Verified server: {command[0]}")
    print("Tunnel ID and Runtime API Key reference are unchanged.")
    print("Restart mcp-lab-tunnel.service to apply the new server binding.")
    return 0

def _agent_config(args):
    config=_load_server_config(args)
    if args.ssh_target:
        target=args.ssh_target
        if not target or target.startswith("-") or any(ch.isspace() or ch in "'\"\x60$;&|<>\\/\x00\r\n" for ch in target):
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
        resolve_executable(config.server_command)
        command=sys.executable
        arguments=[str(ROOT/"bin"/"mcp-lab"),"server","run"]
    print(json.dumps({"mcpServers":{"mcp-lab":{"command":command,"args":arguments}}},indent=2));return 0

def _service_install(args):
    config=_config(args)
    if config.api_key_ref and config.api_key_ref.startswith("env:"):
        raise ConfigError("user systemd services require a file: Runtime API Key reference; env: references are only supported for foreground commands")
    tunnel_binary=_resolve_tunnel_client()
    if any(ch in tunnel_binary for ch in '\\"\r\n'):
        raise ConfigError("tunnel-client path contains characters unsupported by the generated systemd unit")
    unit_path=Path.home()/".config"/"systemd"/"user"/SERVICE_NAME;executable=ROOT/"bin"/"mcp-lab";python=Path(sys.executable).resolve()
    if not executable.is_file():raise ConfigError(f"MCP Lab launcher is missing: {executable}")
    if any(" " in str(path) or '"' in str(path) for path in (ROOT,executable,python)):
        raise ConfigError("repository or interpreter path with spaces is not supported by the simple systemd unit")
    unit=("[Unit]\nDescription=MCP Lab OpenAI Tunnel\nAfter=network-online.target\nWants=network-online.target\n\n"
        "[Service]\nType=simple\n"+f"WorkingDirectory={ROOT}\nExecStart={python} {executable} tunnel run\n"
        +f'Environment="MCP_LAB_TUNNEL_CLIENT={tunnel_binary}"\n'
        +"Restart=on-failure\nRestartSec=5\nNoNewPrivileges=yes\nPrivateTmp=yes\nUMask=0077\n\n"
        "[Install]\nWantedBy=default.target\n")
    if unit_path.exists():
        if unit_path.is_symlink() or not unit_path.is_file():raise ConfigError("existing service unit is not a regular file")
        if unit_path.read_text(encoding="utf-8")==unit:
            print(f"SERVICE UNIT ALREADY CURRENT: {unit_path}");return 0
        raise ConfigError(f"service unit already exists with different content; back it up and remove it before reinstalling: {unit_path}")
    _write_text(unit_path,unit,0o644)
    print(f"SERVICE UNIT CREATED: {unit_path}")
    print("No service was started. The enable command checks for other tunnel-client processes first.")
    print("Next: mcp-lab service enable");return 0

def _service_cgroup_pids(systemctl):
    result=subprocess.run([systemctl,"--user","show","--property=ControlGroup","--value",SERVICE_NAME],
        capture_output=True,text=True,check=False)
    group=result.stdout.strip()
    if result.returncode!=0 or not group or ".." in PurePosixPath(group).parts:return set()
    pids_file=Path("/sys/fs/cgroup")/group.lstrip("/")/"cgroup.procs"
    try:return {int(value) for value in pids_file.read_text().split() if value.isdigit()}
    except OSError:return set()

def _external_tunnel_clients(tunnel_id,*,proc_root=Path("/proc"),exclude_pids=frozenset()):
    if not proc_root.is_dir():raise ConfigError("cannot inspect /proc; refusing an unverifiable tunnel start")
    matches=[]
    for entry in proc_root.iterdir():
        if not entry.name.isdigit() or int(entry.name) in exclude_pids:continue
        try:raw=(entry/"cmdline").read_bytes()
        except (FileNotFoundError,ProcessLookupError):continue
        except PermissionError:
            try:process_name=(entry/"comm").read_text(encoding="utf-8").strip()
            except OSError:continue
            if process_name=="tunnel-client":matches.append((int(entry.name),None))
            continue
        argv=[item.decode("utf-8","replace") for item in raw.split(b"\x00") if item]
        if not argv or Path(argv[0]).name!="tunnel-client":continue
        active_id=None
        for index,arg in enumerate(argv):
            if arg=="--control-plane.tunnel-id" and index+1<len(argv):
                active_id=argv[index+1];break
            if arg.startswith("--control-plane.tunnel-id="):
                active_id=arg.split("=",1)[1];break
        if active_id is None or active_id==tunnel_id:
            matches.append((int(entry.name),active_id))
    return matches

def _assert_no_duplicate_tunnel(config,systemctl):
    excluded=_service_cgroup_pids(systemctl)
    active=_external_tunnel_clients(config.tunnel_id,exclude_pids=excluded)
    if active:
        details=", ".join(f"PID {pid} ({active_id or 'Tunnel ID not visible'})" for pid,active_id in active)
        raise ConfigError("another tunnel-client process may already own this Tunnel ID: "+details+
            ". Stop it manually before enabling or restarting MCP Lab; MCP Lab never kills existing processes.")

def _service_action(args):
    systemctl=shutil.which("systemctl")
    if not systemctl:raise ConfigError("systemctl is not available")
    if args.action in ("enable","restart"):
        config=_config(args)
        _assert_no_duplicate_tunnel(config,systemctl)
    if args.action=="enable":
        subprocess.run([systemctl,"--user","daemon-reload"],check=True)
        return subprocess.run([systemctl,"--user","enable","--now",SERVICE_NAME],check=False).returncode
    if args.action=="restart":return subprocess.run([systemctl,"--user","restart",SERVICE_NAME],check=False).returncode
    if args.action=="stop":return subprocess.run([systemctl,"--user","stop",SERVICE_NAME],check=False).returncode
    if args.action=="status":return subprocess.run([systemctl,"--user","status",SERVICE_NAME,"--no-pager"],check=False).returncode
    raise ConfigError("unsupported service action")

def _install(args):
    lock=ROOT/"runtime"/"requirements.lock"
    if not lock.is_file():raise ConfigError("runtime/requirements.lock is missing; run migrate-home-lab first")
    venv=ROOT/".venv";uv=shutil.which("uv")
    if uv:
        if not venv.exists():subprocess.run([uv,"venv","--python","3.12",str(venv)],cwd=ROOT,check=True)
        command=[uv,"pip","sync","--python",str(venv/"bin"/"python"),str(lock)]
    else:
        python=shutil.which("python3.12")
        if not python:raise ConfigError("Python 3.12 or uv is required")
        if not venv.exists():subprocess.run([python,"-m","venv",str(venv)],cwd=ROOT,check=True)
        command=[str(venv/"bin"/"python"),"-m","pip","install","-r",str(lock)]
    subprocess.run(command,check=True,cwd=ROOT);print(f"RUNTIME ENVIRONMENT READY: {venv}");return 0

def _migrate(args):
    script=ROOT/"scripts"/"migrate_home_lab_runtime.py";command=[sys.executable,str(script)]
    if args.apply:command.append("--apply")
    if args.install:command.append("--install")
    if args.publish:command.append("--publish")
    if args.source_root:command.extend(["--source-root",args.source_root])
    return subprocess.run(command,cwd=ROOT,check=False).returncode


def _verify(args):
    script=ROOT/"scripts"/"verify_runtime.py"
    python=ROOT/".venv"/"bin"/"python"
    if not python.is_file():raise ConfigError("run mcp-lab install before mcp-lab verify")
    command=[str(python),str(script),"--config",str(args.config)]
    if args.expected_count is not None:command.extend(["--expected-count",str(args.expected_count)])
    command.extend(["--timeout",str(args.timeout)])
    return subprocess.run(command,cwd=ROOT,check=False).returncode

def _status(args):
    print(f"Repository: {ROOT}")
    print(f"Runtime server: {'present' if (ROOT/'runtime/server.py').is_file() else 'not migrated'}")
    print(f"Config: {Path(args.config or default_config_path()).expanduser()}")
    try:binary=_resolve_tunnel_client()
    except ConfigError:binary=None
    if binary:
        result=subprocess.run([binary,"--version"],capture_output=True,text=True,check=False)
        print(f"tunnel-client: {(result.stdout or result.stderr).strip()} ({binary})")
    else:print("tunnel-client: not found")
    config_path=Path(args.config or default_config_path()).expanduser()
    if config_path.is_file():
        config=load_config(config_path)
        print(f"Server command: {shlex.join(config.server_command)}")
        if config.tunnel_id:print(f"Tunnel ID: {config.tunnel_id}")
        else:print("Tunnel: not configured")
        if config.api_key_ref:print(f"Runtime API Key reference: {config.api_key_ref}")
    return 0

def _parser():
    parser=argparse.ArgumentParser(prog="mcp-lab",description="MCP Lab operator CLI")
    parser.add_argument("--config",type=Path,default=default_config_path(),help="local MCP Lab config")
    sub=parser.add_subparsers(dest="command",required=True)
    setup=sub.add_parser("setup",help="store Tunnel ID and Runtime API Key reference")
    setup.add_argument("--tunnel-id");setup.add_argument("--api-key-ref");setup.add_argument("--server-command")
    setup.add_argument("--replace-key",action="store_true");setup.add_argument("--force",action="store_true")
    setup.set_defaults(handler=_setup)
    config_cmd=sub.add_parser("config",help="inspect local MCP Lab configuration")
    config_sub=config_cmd.add_subparsers(dest="config_action",required=True)
    config_show=config_sub.add_parser("show");config_show.set_defaults(handler=_config_show)
    config_validate=config_sub.add_parser("validate");config_validate.set_defaults(handler=_config_validate)
    tunnel=sub.add_parser("tunnel",help="manage the official OpenAI tunnel-client")
    tunnel_sub=tunnel.add_subparsers(dest="tunnel_action",required=True)
    doctor=tunnel_sub.add_parser("doctor");doctor.set_defaults(handler=_tunnel_doctor)
    run=tunnel_sub.add_parser("run");run.add_argument("extra",nargs=argparse.REMAINDER);run.set_defaults(handler=_tunnel_run)
    server=sub.add_parser("server",help="select or run the canonical MCP server")
    server_sub=server.add_subparsers(dest="server_action",required=True)
    server_run=server_sub.add_parser("run");server_run.set_defaults(handler=_server_run)
    server_set=server_sub.add_parser("set");server_set.add_argument("--command",required=True);server_set.set_defaults(handler=_server_set)
    agent=sub.add_parser("agent",help="generate a standard MCP client config")
    agent_sub=agent.add_subparsers(dest="agent_action",required=True)
    agent_config=agent_sub.add_parser("config");agent_config.add_argument("--ssh-target");agent_config.add_argument("--remote-root")
    agent_config.set_defaults(handler=_agent_config)
    service=sub.add_parser("service",help="manage the optional user systemd service")
    service_sub=service.add_subparsers(dest="service_action",required=True)
    service_install=service_sub.add_parser("install");service_install.set_defaults(handler=_service_install)
    for action in ("enable","restart","stop","status"):
        item=service_sub.add_parser(action);item.set_defaults(handler=_service_action,action=action)
    install=sub.add_parser("install",help="create the isolated runtime venv");install.set_defaults(handler=_install)
    migrate=sub.add_parser("migrate-home-lab",help="copy the selector-defined runtime into this repository")
    migrate.add_argument("--source-root");migrate.add_argument("--apply",action="store_true")
    migrate.add_argument("--install",action="store_true");migrate.add_argument("--publish",action="store_true")
    migrate.set_defaults(handler=_migrate)
    verify=sub.add_parser("verify",help="run read-only MCP initialize/tools/list checks")
    verify.add_argument("--expected-count",type=int,choices=(41,42))
    verify.add_argument("--timeout",type=float,default=30.0)
    verify.set_defaults(handler=_verify)
    status=sub.add_parser("status",help="show local MCP Lab configuration and toolchain");status.set_defaults(handler=_status)
    return parser

def main(argv:Sequence[str]|None=None)->int:
    args=_parser().parse_args(argv)
    try:return int(args.handler(args))
    except (ConfigError,OSError,subprocess.CalledProcessError,ValueError) as exc:
        print(f"mcp-lab: {exc}",file=sys.stderr);return 1

if __name__=="__main__":raise SystemExit(main())
