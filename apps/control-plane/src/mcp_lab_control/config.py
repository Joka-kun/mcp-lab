"""Small, secret-safe MCP Lab operator configuration."""
from __future__ import annotations
import json, os, re, secrets, shutil, stat, sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_TUNNEL_ID=re.compile(r"^tunnel_(?:[a-z0-9]{4}_)?[a-z0-9]{32}$")
_ENV_REF=re.compile(r"^env:([A-Z_][A-Z0-9_]*)$")
_FILE_REF=re.compile(r"^file:(/[^\s]+)$")
_MAX_CONFIG_BYTES=64*1024

class ConfigError(ValueError):
    """Raised when MCP Lab configuration is missing, unsafe or invalid."""

@dataclass(frozen=True,slots=True)
class MCPConfig:
    tunnel_id: str | None
    api_key_ref: str | None
    server_command: tuple[str,...]
    def as_dict(self)->dict[str,Any]:
        tunnel=None
        if self.tunnel_id is not None or self.api_key_ref is not None:
            tunnel={"id":self.tunnel_id,"api_key_ref":self.api_key_ref}
        return {"schema_version":1,"tunnel":tunnel,"server":{"command":list(self.server_command)}}

def _project_root()->Path:
    configured=os.environ.get("MCP_LAB_ROOT")
    return Path(configured).expanduser().resolve() if configured else Path(__file__).resolve().parents[4]

def server_environment(redacted_env:set[str]|None=None)->dict[str,str]:
    """Environment for a local MCP child, excluding tunnel-only variables."""
    env=os.environ.copy()
    for name in (redacted_env or set())|{"MCP_LAB_TUNNEL_CLIENT","CONTROL_PLANE_API_KEY"}:
        env.pop(name,None)
    return env

def default_config_path()->Path:
    configured=os.environ.get("MCP_LAB_CONFIG_PATH")
    return Path(configured).expanduser() if configured else _project_root()/".state"/"config.json"

def default_secret_path()->Path:
    configured=os.environ.get("MCP_LAB_SECRET_PATH")
    return Path(configured).expanduser() if configured else _project_root()/".secrets"/"runtime-api-key"

def validate_tunnel_id(value:Any)->str:
    if not isinstance(value,str) or not _TUNNEL_ID.fullmatch(value):
        raise ConfigError("Tunnel ID must be a full tunnel_ identifier")
    return value

def validate_api_key_ref(value:Any)->str:
    if not isinstance(value,str) or "\x00" in value:
        raise ConfigError("Runtime API Key must be stored as env:NAME or file:/absolute/path")
    if _ENV_REF.fullmatch(value) or _FILE_REF.fullmatch(value):return value
    raise ConfigError("Never put a literal API key in config; use env:NAME or file:/absolute/path")

def validate_server_command(value:Any)->tuple[str,...]:
    if not isinstance(value,(list,tuple)) or not 1<=len(value)<=64:
        raise ConfigError("server.command must be an argv array with 1 to 64 items")
    command=[]
    for index,item in enumerate(value):
        if not isinstance(item,str) or not item or "\x00" in item or len(item)>4096:
            raise ConfigError(f"server.command[{index}] is invalid")
        command.append(item)
    return tuple(command)

def _reject_constant(value:str)->None:
    raise ConfigError(f"non-standard JSON constant is forbidden: {value}")

def _unique_object(pairs:list[tuple[str,Any]])->dict[str,Any]:
    result={}
    for key,value in pairs:
        if key in result:raise ConfigError(f"duplicate JSON key: {key}")
        result[key]=value
    return result

def _read_config(path:Path)->dict[str,Any]:
    flags=os.O_RDONLY|getattr(os,"O_CLOEXEC",0)|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0)
    try:fd=os.open(path,flags)
    except OSError as exc:raise ConfigError(f"configuration is not accessible or is a symlink: {path}") from exc
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):raise ConfigError("configuration must be a regular file")
        if info.st_size>_MAX_CONFIG_BYTES:raise ConfigError("configuration exceeds 64 KiB")
        with os.fdopen(fd,"rb") as handle:
            fd=-1;raw=handle.read(_MAX_CONFIG_BYTES+1)
        if len(raw)>_MAX_CONFIG_BYTES:raise ConfigError("configuration exceeds 64 KiB")
        value=json.loads(raw.decode("utf-8"),object_pairs_hook=_unique_object,parse_constant=_reject_constant)
    except (OSError,UnicodeError,json.JSONDecodeError) as exc:
        raise ConfigError("configuration is not valid UTF-8 JSON") from exc
    finally:
        if fd>=0:os.close(fd)
    if not isinstance(value,dict):raise ConfigError("configuration root must be an object")
    return value

def _decode_config(data:dict[str,Any])->MCPConfig:
    if set(data)!={"schema_version","tunnel","server"} or type(data.get("schema_version")) is not int or data["schema_version"]!=1:
        raise ConfigError("unsupported configuration shape or schema_version")
    tunnel=data.get("tunnel");server=data.get("server")
    if tunnel is None:
        tunnel_id=None;api_key_ref=None
    else:
        if not isinstance(tunnel,dict) or set(tunnel)!={"id","api_key_ref"}:
            raise ConfigError("tunnel must be null or contain exactly id and api_key_ref")
        tunnel_id=validate_tunnel_id(tunnel["id"])
        api_key_ref=validate_api_key_ref(tunnel["api_key_ref"])
    if not isinstance(server,dict) or set(server)!={"command"}:
        raise ConfigError("server must contain exactly command")
    return MCPConfig(tunnel_id,api_key_ref,validate_server_command(server["command"]))

def load_config(path:str|Path|None=None)->MCPConfig:
    return _decode_config(_read_config(Path(path or default_config_path()).expanduser()))

def load_optional_config(path:str|Path|None=None)->MCPConfig|None:
    target=Path(path or default_config_path()).expanduser()
    try:target.lstat()
    except FileNotFoundError:return None
    return load_config(target)

def load_server_config(path:str|Path|None,repository_root:str|Path)->MCPConfig:
    """Only an absent configuration permits the canonical default binding."""
    config=load_optional_config(path)
    return config if config is not None else MCPConfig(None,None,default_server_command(repository_root))

def _check_private_directory(fd:int)->None:
    info=os.fstat(fd);mode=info.st_mode
    if mode&(stat.S_IWGRP|stat.S_IWOTH):
        if not mode&stat.S_ISVTX or info.st_uid not in (0,os.geteuid()):
            raise ConfigError("private file path must not traverse group/world-writable directories")

def _open_private_parent(parent:Path, *, create:bool=True)->int:
    """Open every directory component without symlinks; create only for writes."""
    if not parent.is_absolute():parent=Path.cwd()/parent
    if ".." in parent.parts:raise ConfigError("private file parent must not contain '..'")
    directory_flag=getattr(os,"O_DIRECTORY",0);nofollow_flag=getattr(os,"O_NOFOLLOW",0)
    if not directory_flag or not nofollow_flag:
        raise ConfigError("safe private paths require O_DIRECTORY and O_NOFOLLOW")
    flags=os.O_RDONLY|getattr(os,"O_CLOEXEC",0)|directory_flag|nofollow_flag
    try:fd=os.open("/",flags)
    except OSError as exc:raise ConfigError("private file root is not accessible") from exc
    try:
        _check_private_directory(fd)
        for component in parent.parts[1:]:
            try:child=os.open(component,flags,dir_fd=fd)
            except FileNotFoundError:
                if not create:raise
                try:os.mkdir(component,0o700,dir_fd=fd)
                except FileExistsError:pass
                child=os.open(component,flags,dir_fd=fd)
            previous=fd;fd=child;os.close(previous)
            _check_private_directory(fd)
        return fd
    except ConfigError:
        os.close(fd);raise
    except OSError as exc:
        os.close(fd)
        raise ConfigError("private file parent must be an accessible directory without symlink components") from exc

def _write_private_file(target:Path,payload:bytes,*,replace:bool)->Path:
    """Publish a private file through a pinned directory descriptor."""
    requested=Path(target).expanduser()
    if ".." in requested.parts:raise ConfigError("private file target must not contain '..'")
    target=requested if requested.is_absolute() else Path.cwd()/requested
    if not target.name or target.name in {".",".."}:
        raise ConfigError("private file target must be a clean file path")
    parent_fd=_open_private_parent(target.parent)
    temporary=f".mcp-lab-private-{secrets.token_hex(16)}"
    file_fd=None
    try:
        try:info=os.stat(target.name,dir_fd=parent_fd,follow_symlinks=False)
        except FileNotFoundError:pass
        else:
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid():
                raise ConfigError("private file target must be a regular file owned by the current user")
            if not replace:raise ConfigError("secret file already exists; use --replace-key to rotate it")
        flags=os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,"O_CLOEXEC",0)|getattr(os,"O_NOFOLLOW",0)
        file_fd=os.open(temporary,flags,0o600,dir_fd=parent_fd)
        os.fchmod(file_fd,0o600)
        with os.fdopen(file_fd,"wb") as handle:
            file_fd=None
            handle.write(payload);handle.flush();os.fsync(handle.fileno())
        if replace:
            os.replace(temporary,target.name,src_dir_fd=parent_fd,dst_dir_fd=parent_fd)
        else:
            try:os.link(temporary,target.name,src_dir_fd=parent_fd,dst_dir_fd=parent_fd,follow_symlinks=False)
            except FileExistsError as exc:
                raise ConfigError("secret file already exists; use --replace-key to rotate it") from exc
            os.unlink(temporary,dir_fd=parent_fd)
        os.fsync(parent_fd)
    except ConfigError:raise
    except OSError as exc:raise ConfigError(f"private file write failed: {target}") from exc
    finally:
        try:
            if file_fd is not None:os.close(file_fd)
        finally:
            try:os.unlink(temporary,dir_fd=parent_fd)
            except FileNotFoundError:pass
            finally:os.close(parent_fd)
    return requested

def save_config(config:MCPConfig,path:str|Path|None=None)->Path:
    data=config.as_dict()
    _decode_config(data)
    payload=(json.dumps(data,indent=2,sort_keys=True)+"\n").encode()
    if len(payload)>_MAX_CONFIG_BYTES:raise ConfigError("configuration exceeds 64 KiB")
    return _write_private_file(Path(path or default_config_path()).expanduser(),payload,replace=True)

def write_secret(secret:str,path:str|Path|None=None,*,replace:bool=False)->Path:
    if not isinstance(secret,str) or len(secret.strip())<16 or any(ch.isspace() for ch in secret.strip()) or "\x00" in secret:
        raise ConfigError("Runtime API Key is empty, implausibly short or contains whitespace")
    return _write_private_file(Path(path or default_secret_path()).expanduser(),secret.strip().encode(),replace=replace)

def validate_secret_available(api_key_ref:str)->None:
    ref=validate_api_key_ref(api_key_ref);env_match=_ENV_REF.fullmatch(ref)
    if env_match:
        if not os.environ.get(env_match.group(1)):raise ConfigError(f"required environment variable is not set: {env_match.group(1)}")
        return
    match=_FILE_REF.fullmatch(ref);assert match is not None
    path=Path(match.group(1))
    nofollow=getattr(os,"O_NOFOLLOW",None)
    if nofollow is None:raise ConfigError("safe Runtime API Key validation requires O_NOFOLLOW")
    if not path.name or path.name in {".",".."}:
        raise ConfigError("Runtime API Key reference must point to a regular file")
    parent_fd=_open_private_parent(path.parent,create=False)
    file_fd=None
    try:
        flags=os.O_RDONLY|nofollow|getattr(os,"O_CLOEXEC",0)|getattr(os,"O_NONBLOCK",0)
        try:file_fd=os.open(path.name,flags,dir_fd=parent_fd)
        except OSError as exc:raise ConfigError(f"Runtime API Key file is not accessible or is a symlink: {path}") from exc
        info=os.fstat(file_fd)
    finally:
        if file_fd is not None:os.close(file_fd)
        os.close(parent_fd)
    if not stat.S_ISREG(info.st_mode):raise ConfigError("Runtime API Key reference must point to a regular file")
    if info.st_uid!=os.geteuid():raise ConfigError("Runtime API Key file must be owned by the current user")
    mode=stat.S_IMODE(info.st_mode)
    if mode&~0o600:raise ConfigError("Runtime API Key file permissions must be 0600 or stricter")
    if not mode&stat.S_IRUSR:raise ConfigError("Runtime API Key file must be readable by the current user")
    if info.st_size<16:raise ConfigError("Runtime API Key file is empty or implausibly short")

def default_server_command(repository_root:str|Path)->tuple[str,...]:
    root=Path(repository_root).resolve()
    server=root/"runtime"/"server.py"
    if not server.is_file():raise ConfigError(f"canonical MCP server is not installed yet: {server}")
    python=os.environ.get("MCP_LAB_PYTHON") or sys.executable
    return python,str(server)

def resolve_executable(command:tuple[str,...])->str:
    executable=command[0]
    if os.path.sep in executable:
        path=Path(executable).expanduser()
        if not path.is_file() or not os.access(path,os.X_OK):raise ConfigError(f"server executable is missing or not executable: {path}")
        return str(path.resolve())
    resolved=shutil.which(executable)
    if not resolved:raise ConfigError(f"server executable is not on PATH: {executable}")
    return resolved
