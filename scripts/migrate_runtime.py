#!/usr/bin/env python3
"""Copy the exact selector-defined MCP runtime into MCP Lab; never mutate the source."""
from __future__ import annotations
import argparse, ast, hashlib, json, os, re, shutil, stat, subprocess, sys, tempfile
from pathlib import Path
from typing import Iterable

DEFAULT_SOURCE_ROOT=Path(os.environ.get("MCP_LAB_SOURCE_ROOT","/source"))
DEFAULT_DEPLOYED_ROOT=Path(os.environ.get("MCP_LAB_DEPLOYED_ROOT","/deployed"))
EXPECTED_DEPLOYED_VERSIONS={"python":"3.12.3","mcp":"1.30.0","pydantic":"2.14.3"}
EXPECTED_SELECTOR_SHA256="b69e869481ae2dec583b14d26e0b2e206e98af4ce1e935195e93b3b73e960910"
EXPECTED_SERVER_SHA256="bb5feeb374090cc8c487b6b0eef4bb4cf46748d010b9a7c8a361b8fc32845286"
EXPECTED_SOURCE_FREEZE_SHA256="5ec9bc6a72d8aac3d8d6a72071bfade9f84dff49f07d17ebaa9a9982bf54fd11"
EXPECTED_PRODUCT_LOCK_SHA256="6d560355f7599322d8417e713e334ee261af33bef86a13191f49c2ab47610cfa"
PRODUCT_ROOT=Path(__file__).resolve().parents[1]
PRODUCT_REQUIREMENTS_INPUT=Path(os.environ.get("MCP_LAB_REQUIREMENTS_INPUT",PRODUCT_ROOT/"lock-input"/"requirements.in"))
PRODUCT_REQUIREMENTS_LOCK=Path(os.environ.get("MCP_LAB_REQUIREMENTS_LOCK",PRODUCT_ROOT/"runtime"/"requirements.lock"))
EXPECTED_RUNTIME_PYTHON_FILES=51
EXPECTED_IMPORTED_PYTHON_FILES=56
EXPECTED_REGISTRATIONS=38
MAX_SOURCE_FILE_BYTES=2*1024*1024
CANDIDATES=("homelab_artifact_intake_candidate.py","homelab_git_receipts_candidate.py",
 "homelab_scoped_router_candidate.py","homelab_artifact_reservation_candidate.py",
 "homelab_artifact_file_reference.py","homelab_stage3_readonly_candidate.py","homelab_archive_custody.py")
EXCLUDED=frozenset({"homelab_fcc_temporary.py"})
COLLISION_ALLOW={"homelab_scoped_router_candidate.py":("1cf70937d65e","58eee02245e6")}

class MigrationError(RuntimeError): pass

def sha256_bytes(data: bytes)->str:return hashlib.sha256(data).hexdigest()

_DIR_FLAGS=os.O_RDONLY|getattr(os,"O_CLOEXEC",0)|getattr(os,"O_DIRECTORY",0)|getattr(os,"O_NOFOLLOW",0)
_FILE_FLAGS=os.O_RDONLY|getattr(os,"O_CLOEXEC",0)|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0)

def _fingerprint(info:os.stat_result)->tuple[int,int,int,int,int,int]:
    return (info.st_dev,info.st_ino,info.st_mode,info.st_size,info.st_mtime_ns,info.st_ctime_ns)

def _open_directory_at(parent_fd:int,name:str,label:str)->int:
    if not isinstance(name,str) or not name or name in {".",".."} or "/" in name or "\x00" in name:
        raise MigrationError("invalid directory component: "+str(label))
    try:fd=os.open(name,_DIR_FLAGS,dir_fd=parent_fd)
    except OSError as exc:raise MigrationError("cannot open directory safely: "+str(label)) from exc
    if not stat.S_ISDIR(os.fstat(fd).st_mode):
        os.close(fd)
        raise MigrationError("source path is not a directory: "+str(label))
    return fd

def _open_directory(path:Path)->int:
    path=Path(path)
    if not path.is_absolute():path=Path.cwd()/path
    if ".." in path.parts or not getattr(os,"O_DIRECTORY",0) or not getattr(os,"O_NOFOLLOW",0):
        raise MigrationError("safe source paths require an absolute path, O_DIRECTORY and O_NOFOLLOW")
    try:fd=os.open(path.anchor,_DIR_FLAGS)
    except OSError as exc:raise MigrationError("cannot open directory safely: "+str(path)) from exc
    try:
        for component in path.parts[1:]:
            child=_open_directory_at(fd,component,str(path))
            os.close(fd)
            fd=child
        return fd
    except BaseException:
        os.close(fd)
        raise

def _read_regular_file_at(dir_fd:int,name:str,max_bytes:int=MAX_SOURCE_FILE_BYTES,label:str|None=None)->bytes:
    display=str(label or name)
    if not isinstance(name,str) or not name or name in {".",".."} or "/" in name or "\x00" in name:
        raise MigrationError("invalid source filename: "+display)
    if type(max_bytes) is not int or max_bytes<0:
        raise MigrationError("invalid source file size limit")
    try:fd=os.open(name,_FILE_FLAGS,dir_fd=dir_fd)
    except OSError as exc:raise MigrationError("cannot open source file safely: "+display) from exc
    try:
        before=os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise MigrationError("source is not a regular file: "+Path(display).name)
        if before.st_size>max_bytes:
            raise MigrationError(f"source file exceeds {max_bytes} bytes: {Path(display).name}")
        chunks=[];total=0
        while True:
            chunk=os.read(fd,min(65536,max_bytes+1-total))
            if not chunk:break
            total+=len(chunk)
            if total>max_bytes:
                raise MigrationError(f"source file exceeds {max_bytes} bytes: {Path(display).name}")
            chunks.append(chunk)
        after=os.fstat(fd)
        if _fingerprint(before)!=_fingerprint(after) or total!=before.st_size:
            raise MigrationError("source file changed during read: "+display)
        try:current=os.stat(name,dir_fd=dir_fd,follow_symlinks=False)
        except OSError as exc:raise MigrationError("source file path changed during read: "+display) from exc
        if not stat.S_ISREG(current.st_mode) or _fingerprint(current)!=_fingerprint(before):
            raise MigrationError("source file path changed during read: "+display)
        return b"".join(chunks)
    finally:os.close(fd)

def _assert_pinned_directory(parent_fd:int,name:str,dir_fd:int,before:os.stat_result,label:str)->None:
    try:current=os.stat(name,dir_fd=parent_fd,follow_symlinks=False)
    except OSError as exc:raise MigrationError(label+" changed during verification") from exc
    after=os.fstat(dir_fd)
    if (not stat.S_ISDIR(current.st_mode) or _fingerprint(current)!=_fingerprint(before)
            or _fingerprint(after)!=_fingerprint(before)):
        raise MigrationError(label+" changed during verification")

def read_regular_file(path:Path,max_bytes:int=MAX_SOURCE_FILE_BYTES)->bytes:
    path=Path(path)
    if not path.is_absolute():path=Path.cwd()/path
    if ".." in path.parts or not path.name:
        raise MigrationError("invalid source file path: "+str(path))
    try:parent_fd=_open_directory(path.parent)
    except MigrationError as exc:raise MigrationError("cannot open source parent safely: "+str(path)) from exc
    try:return _read_regular_file_at(parent_fd,path.name,max_bytes,str(path))
    finally:os.close(parent_fd)

def validate_selector_bytes(selector_bytes:bytes,lock_bytes:bytes,server_bytes:bytes)->None:
    if sha256_bytes(selector_bytes)!=EXPECTED_SELECTOR_SHA256:
        raise MigrationError("deployment selector changed since the reviewed checkpoint; stop and re-review it")
    if sha256_bytes(lock_bytes)!=EXPECTED_SOURCE_FREEZE_SHA256:
        raise MigrationError("runtime dependency lock changed since the reviewed checkpoint; stop and re-review it")
    if sha256_bytes(server_bytes)!=EXPECTED_SERVER_SHA256:
        raise MigrationError("canonical server.py changed since the reviewed checkpoint; stop and re-review it")
    try:selector_text=selector_bytes.decode("utf-8")
    except UnicodeError as exc:raise MigrationError("deployment selector is not UTF-8") from exc
    markers=[*CANDIDATES,*EXCLUDED,"homelab_scoped_router_candidate.py:1cf70937d65e:58eee02245e6"]
    missing=[marker for marker in markers if marker not in selector_text]
    if missing:raise MigrationError("selector contents do not match the reviewed module set: "+", ".join(missing))

def _normalized_distribution_name(name:str)->str:
    return re.sub(r"[-_.]+","-",name).lower()


def _parse_exact_pins(raw:bytes,label:str)->dict[str,str]:
    try:text=raw.decode("utf-8")
    except UnicodeError as exc:raise MigrationError(f"{label} is not UTF-8") from exc
    result={}
    for line in text.splitlines():
        value=line.strip()
        if not value or value.startswith("#"):continue
        match=re.fullmatch(r"([A-Za-z0-9_.-]+)==([A-Za-z0-9_.+!-]+)",value)
        if not match:raise MigrationError(f"{label} contains a non-exact dependency pin: {value!r}")
        name,version=match.groups();key=_normalized_distribution_name(name)
        if key in result:raise MigrationError(f"{label} contains a duplicate dependency: {name}")
        result[key]=version
    return result


def validate_product_lock(source_freeze:bytes,input_bytes:bytes,lock_bytes:bytes)->None:
    """Bind the product hash lock to the exact deployed freeze and reviewed input."""
    if sha256_bytes(lock_bytes)!=EXPECTED_PRODUCT_LOCK_SHA256:
        raise MigrationError("product hash lock changed since the reviewed checkpoint; regenerate and re-review it")
    source_pins=_parse_exact_pins(source_freeze,"deployed source freeze")
    if source_pins.pop("pip",None)!="24.0":
        raise MigrationError("deployed source freeze must contain installer-only pip==24.0")
    input_pins=_parse_exact_pins(input_bytes,"product requirements.in")
    if source_pins!=input_pins:
        raise MigrationError("product application pins do not match the deployed source freeze after excluding pip")

    try:lines=lock_bytes.decode("utf-8").splitlines()
    except UnicodeError as exc:raise MigrationError("product hash lock is not UTF-8") from exc
    packages={};current=None
    for raw_line in lines:
        line=raw_line.strip()
        if not line or line.startswith("#"):continue
        if line.endswith("\\"):line=line[:-1].rstrip()
        if line.startswith("--hash="):
            if current is None or not re.fullmatch(r"--hash=sha256:[0-9a-f]{64}",line):
                raise MigrationError("product hash lock contains an invalid hash record")
            packages[current]["hashes"]+=1
            continue
        match=re.fullmatch(r"([A-Za-z0-9_.-]+)==([A-Za-z0-9_.+!-]+)(?:\s*;\s*(.+))?",line)
        if not match:raise MigrationError(f"product hash lock contains an unsupported line: {line!r}")
        name,version,marker=match.groups();key=_normalized_distribution_name(name)
        if key in packages:raise MigrationError(f"product hash lock contains a duplicate package: {name}")
        packages[key]={"version":version,"marker":marker,"hashes":0}
        current=key
    if not packages or any(item["hashes"]<1 for item in packages.values()):
        raise MigrationError("every product lock package must have at least one SHA-256 hash")
    if "pip" in packages:
        raise MigrationError("installer-only pip must not be installed as an application dependency")
    for name,version in input_pins.items():
        if packages.get(name,{}).get("version")!=version:
            raise MigrationError(f"product hash lock does not contain the reviewed application pin: {name}=={version}")


def load_product_lock(source_freeze:bytes)->bytes:
    input_bytes=read_regular_file(PRODUCT_REQUIREMENTS_INPUT,128*1024)
    lock_bytes=read_regular_file(PRODUCT_REQUIREMENTS_LOCK,128*1024)
    validate_product_lock(source_freeze,input_bytes,lock_bytes)
    return lock_bytes


def collect_sources(source_root:Path,*,expected_runtime_count:int=EXPECTED_RUNTIME_PYTHON_FILES,
    candidates:Iterable[str]=CANDIDATES,excluded:frozenset[str]=EXCLUDED,
    collision_allow:dict[str,tuple[str,str]]|None=None,
    expected_imported_count:int=EXPECTED_IMPORTED_PYTHON_FILES):
    source_root=Path(source_root)
    if not source_root.is_absolute():raise MigrationError("source root must be absolute")
    if ".." in source_root.parts or not source_root.name:raise MigrationError("invalid source root")
    parent_fd=_open_directory(source_root.parent)
    root_fd=None;deployment_fd=None;runtime_fd=None;candidates_fd=None
    try:
        root_fd=_open_directory_at(parent_fd,source_root.name,str(source_root))
        root_before=os.fstat(root_fd)
        deployment_fd=_open_directory_at(root_fd,"deployment",str(source_root/"deployment"))
        runtime_fd=_open_directory_at(root_fd,"runtime",str(source_root/"runtime"))
        candidates_fd=_open_directory_at(root_fd,"candidates",str(source_root/"candidates"))
        deployment_before=os.fstat(deployment_fd);runtime_before=os.fstat(runtime_fd);candidates_before=os.fstat(candidates_fd)
        selector_bytes=_read_regular_file_at(deployment_fd,"deploy_runtime_20261130.sh",128*1024,str(source_root/"deployment/deploy_runtime_20261130.sh"))
        lock_bytes=_read_regular_file_at(root_fd,"runtime-requirements.lock.txt",128*1024,str(source_root/"runtime-requirements.lock.txt"))
        server_bytes=_read_regular_file_at(runtime_fd,"server.py",MAX_SOURCE_FILE_BYTES,str(source_root/"runtime/server.py"))
        validate_selector_bytes(selector_bytes,lock_bytes,server_bytes)
        runtime_paths=sorted(name for name in os.listdir(runtime_fd) if name.endswith(".py"))
        if len(runtime_paths)!=expected_runtime_count:
            raise MigrationError(f"runtime module count changed: expected {expected_runtime_count}, found {len(runtime_paths)}")
        selected={}
        for name in runtime_paths:
            if name in excluded:continue
            selected[name]=server_bytes if name=="server.py" else _read_regular_file_at(runtime_fd,name,MAX_SOURCE_FILE_BYTES,str(source_root/"runtime"/name))
        collision_allow=COLLISION_ALLOW if collision_allow is None else collision_allow
        candidate_sources=[]
        for name in candidates:
            if not isinstance(name,str) or not name or Path(name).name!=name or name in {".",".."}:
                raise MigrationError("invalid selected candidate basename")
            runtime_exists=name in runtime_paths
            try:info=os.stat(name,dir_fd=candidates_fd,follow_symlinks=False)
            except FileNotFoundError:candidate_exists=False
            except OSError as exc:raise MigrationError("cannot inspect candidate input: "+name) from exc
            else:
                if stat.S_ISLNK(info.st_mode):
                    raise MigrationError("symlinked candidate input: "+name)
                candidate_exists=True
            if runtime_exists and name in excluded:
                raise MigrationError("selected candidate is explicitly excluded: "+name)
            if not runtime_exists and not candidate_exists:
                raise MigrationError("selected candidate is missing from both source roots: "+name)
            if runtime_exists:
                runtime_data=selected[name]
                if candidate_exists:
                    candidate_data=_read_regular_file_at(candidates_fd,name,MAX_SOURCE_FILE_BYTES,str(source_root/"candidates"/name))
                    if runtime_data!=candidate_data:
                        expected=collision_allow.get(name)
                        actual=(sha256_bytes(runtime_data)[:12],sha256_bytes(candidate_data)[:12])
                        if expected is None or actual!=expected:
                            raise MigrationError(f"unreviewed basename collision for {name}: runtime={actual[0]} candidate={actual[1]}")
            else:
                selected[name]=_read_regular_file_at(candidates_fd,name,MAX_SOURCE_FILE_BYTES,str(source_root/"candidates"/name))
                candidate_sources.append(name)
        if len(selected)!=expected_imported_count:
            raise MigrationError(f"selected runtime size changed: expected {expected_imported_count}, found {len(selected)}")
        if set(selected)&set(excluded):
            raise MigrationError("an explicitly excluded module entered the migration set")
        metadata={"schema_version":1,"source_kind":"selector-defined canonical MCP runtime",
          "selector":"deployment/deploy_runtime_20261130.sh","selector_sha256":EXPECTED_SELECTOR_SHA256,
          "server_sha256":EXPECTED_SERVER_SHA256,"source_runtime_freeze_sha256":EXPECTED_SOURCE_FREEZE_SHA256,
          "runtime_python_file_count":expected_runtime_count,"imported_python_file_count":len(selected),
          "excluded_files":sorted(excluded),"selected_candidate_inputs":candidate_sources,
          "collision_resolution":{name:{"runtime_sha256_prefix":v[0],"candidate_sha256_prefix":v[1],"selected":"runtime"}
            for name,v in sorted(collision_allow.items()) if name in selected},
          "state_policy":"project indexes, registries, databases, secrets, logs and service state are intentionally not copied"}
        _assert_pinned_directory(root_fd,"deployment",deployment_fd,deployment_before,"deployment selector directory")
        _assert_pinned_directory(root_fd,"runtime",runtime_fd,runtime_before,"runtime source directory")
        _assert_pinned_directory(root_fd,"candidates",candidates_fd,candidates_before,"candidate source directory")
        _assert_pinned_directory(parent_fd,source_root.name,root_fd,root_before,"source root")
        return selected,metadata,lock_bytes
    finally:
        if candidates_fd is not None:os.close(candidates_fd)
        if runtime_fd is not None:os.close(runtime_fd)
        if deployment_fd is not None:os.close(deployment_fd)
        if root_fd is not None:os.close(root_fd)
        os.close(parent_fd)
def read_json_object(raw:bytes)->dict:
    def unique(pairs):
        result={}
        for key,value in pairs:
            if key in result:raise MigrationError("duplicate JSON key: "+key)
            result[key]=value
        return result
    def reject_constant(value):
        raise MigrationError("invalid JSON constant: "+value)
    try:obj=json.loads(raw,object_pairs_hook=unique,parse_constant=reject_constant)
    except (ValueError,UnicodeError) as exc:raise MigrationError("invalid JSON object") from exc
    if not isinstance(obj,dict):raise MigrationError("expected a JSON object")
    return obj

def verify_deployed(deployed:Path,selected:dict[str,bytes]):
    """Compare actual deployed bytes and manifest through one pinned directory."""
    deployed=Path(deployed)
    if not deployed.is_absolute():deployed=Path.cwd()/deployed
    if ".." in deployed.parts or not deployed.name:
        raise MigrationError("deployed runtime must be a real directory")
    parent_fd=_open_directory(deployed.parent)
    deployed_fd=None
    try:
        try:deployed_fd=_open_directory_at(parent_fd,deployed.name,str(deployed))
        except MigrationError as exc:raise MigrationError("deployed runtime must be a real directory") from exc
        before=os.fstat(deployed_fd)
        raw=_read_regular_file_at(deployed_fd,"deployment_sha256.json",256*1024,str(deployed/"deployment_sha256.json"))
        manifest=read_json_object(raw)
        if any(manifest.get(k)!=v for k,v in EXPECTED_DEPLOYED_VERSIONS.items()):
            raise MigrationError("deployment version stamp changed; review the baseline")
        expected={name:sha256_bytes(value) for name,value in selected.items()}
        recorded=manifest.get("files")
        if not isinstance(recorded,dict) or any(
            not isinstance(name,str) or Path(name).name!=name or not name.endswith(".py")
            or not isinstance(digest,str) or len(digest)!=64
            or any(ch not in "0123456789abcdef" for ch in digest)
            for name,digest in recorded.items()
        ):
            raise MigrationError("invalid deployment manifest file inventory")
        present={name for name in os.listdir(deployed_fd) if name.endswith(".py")}
        errors=[]
        if set(expected)!=set(recorded):
            errors.append("deployment manifest does not match selected source hashes: missing="+
                repr(sorted(set(expected)-set(recorded)))+" extra="+repr(sorted(set(recorded)-set(expected))))
        if present!=set(expected):
            errors.append("deployed Python inventory mismatch: missing="+repr(sorted(set(expected)-present))+
                " extra="+repr(sorted(present-set(expected))))
        source_drift=[];deployed_drift=[];manifest_drift=[];all_different=[];unrecorded_drift=[]
        for name in sorted(set(expected)&present):
            source_hash=expected[name]
            recorded_hash=recorded.get(name)
            deployed_hash=sha256_bytes(_read_regular_file_at(deployed_fd,name,MAX_SOURCE_FILE_BYTES,str(deployed/name)))
            if recorded_hash is None:
                if source_hash!=deployed_hash:unrecorded_drift.append(name)
            elif source_hash==recorded_hash==deployed_hash:
                continue
            elif recorded_hash==deployed_hash:source_drift.append(name)
            elif source_hash==recorded_hash:deployed_drift.append(name)
            elif source_hash==deployed_hash:manifest_drift.append(name)
            else:all_different.append(name)
        if source_drift:
            errors.append("deployment manifest does not match selected source hashes (source differs; deployed matches manifest): "+repr(source_drift))
        if deployed_drift:
            errors.append("deployed file digest mismatch (source matches manifest): "+repr(deployed_drift))
        if manifest_drift:
            errors.append("deployment manifest does not match selected source hashes (source matches deployed): "+repr(manifest_drift))
        if all_different:
            errors.append("all three hashes differ: "+repr(all_different))
        if unrecorded_drift:
            errors.append("deployed file digest mismatch (no manifest entry): "+repr(unrecorded_drift))
        _assert_pinned_directory(parent_fd,deployed.name,deployed_fd,before,"deployed runtime")
        if errors:raise MigrationError("; ".join(errors))
        return sha256_bytes(raw)
    finally:
        if deployed_fd is not None:os.close(deployed_fd)
        os.close(parent_fd)

def scan_secrets(stage:Path):
    gitleaks=shutil.which("gitleaks")
    if not gitleaks:raise MigrationError("gitleaks is required; install the pinned v8.30.1 binary first")
    version=subprocess.run([gitleaks,"version"],capture_output=True,text=True,check=False,timeout=15)
    version_text=(version.stdout or version.stderr).strip()
    if version.returncode!=0 or version_text not in {"8.30.1","v8.30.1"}:
        raise MigrationError("expected Gitleaks 8.30.1, found "+(version_text or "unknown"))
    result=subprocess.run([gitleaks,"dir","--redact","--no-banner",str(stage)],capture_output=True,text=True,check=False,timeout=120)
    if result.stdout:print(result.stdout.rstrip())
    if result.stderr:print(result.stderr.rstrip(),file=sys.stderr)
    if result.returncode!=0:raise MigrationError("Gitleaks found a possible secret; nothing was copied")

def compile_source_bytes(sources:dict[str,bytes])->dict[str,ast.Module]:
    """Compile the exact captured bytes once and retain each AST for registrar checks."""
    parsed={}
    for name,data in sorted(sources.items()):
        if not name.endswith(".py"):continue
        if Path(name).name!=name:
            raise MigrationError("invalid source basename: "+name)
        try:
            tree=ast.parse(data,filename=name)
            compile(tree,name,"exec")
        except (SyntaxError,ValueError) as exc:
            raise MigrationError(f"Python syntax check failed for {name}: {exc}") from exc
        parsed[name]=tree
    return parsed

def validate_registrations(parsed_sources:dict[str,ast.Module])->int:
    """Validate literal registrar definitions using only the syntax-checked AST snapshot."""
    if not isinstance(parsed_sources,dict):
        raise MigrationError("missing syntax-checked source map")
    def source_tree(name:str)->ast.Module:
        tree=parsed_sources.get(name)
        if not isinstance(tree,ast.Module):
            raise MigrationError("missing syntax-checked source: "+name)
        return tree

    try:
        tree=source_tree("server.py")
        values=[]
        for node in tree.body:
            if isinstance(node,ast.AnnAssign) and isinstance(node.target,ast.Name) and node.target.id=="REGISTRATIONS":
                values.append(node.value)
            elif isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id=="REGISTRATIONS" for t in node.targets):
                values.append(node.value)
        if len(values)!=1:raise MigrationError("expected one literal REGISTRATIONS table")
        entries=ast.literal_eval(values[0])
    except (SyntaxError,ValueError,TypeError) as exc:
        raise MigrationError("invalid literal REGISTRATIONS table") from exc
    if not isinstance(entries,(tuple,list)) or len(entries)!=EXPECTED_REGISTRATIONS:
        raise MigrationError("unexpected registrar count")
    seen=set()
    for entry in entries:
        if not isinstance(entry,(tuple,list)) or len(entry)!=2 or not all(isinstance(v,str) and v.isidentifier() for v in entry):
            raise MigrationError("invalid registrar entry")
        module,name=entry
        if module in seen:raise MigrationError("duplicate registrar module: "+module)
        seen.add(module)
        module_tree=source_tree(module+".py")
        if not any(isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)) and node.name==name for node in module_tree.body):
            raise MigrationError("missing top-level registrar definition: "+module+"."+name)
    return len(entries)

def check_runtime_toolchain():
    if sys.version_info[:2]!=(3,12):
        raise MigrationError("migration must run on the image's Python 3.12 interpreter")
    print(f"BUILD TOOLCHAIN PASS: Python {sys.version.split()[0]}")

MANIFEST_NAME="SOURCE-MANIFEST.json"

def snapshot_manifest(files:dict[str,bytes],metadata:dict)->bytes:
    """The bytes scanned in preflight are the bytes written during staging."""
    for name in files:
        if Path(name).name!=name or name in {"",".","..",MANIFEST_NAME}:
            raise MigrationError("invalid staging basename")
    manifest={**metadata,"files":{name:sha256_bytes(data) for name,data in sorted(files.items())}}
    return (json.dumps(manifest,indent=2,sort_keys=True)+"\n").encode("utf-8")

def write_snapshot(target:Path,files:dict[str,bytes],manifest:bytes):
    """Create and verify every file relative to one pinned staging directory."""
    target=Path(target)
    directory_fd=_open_directory(target)
    try:
        entries=[*sorted(files.items()),(MANIFEST_NAME,manifest)]
        for name,data in entries:
            if not isinstance(name,str) or Path(name).name!=name or name in {"",".",".."}:
                raise MigrationError("invalid staging basename")
            flags=os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,"O_CLOEXEC",0)|getattr(os,"O_NOFOLLOW",0)
            try:file_fd=os.open(name,flags,0o666,dir_fd=directory_fd)
            except OSError as exc:raise MigrationError("cannot create staged file: "+name) from exc
            try:
                if not stat.S_ISREG(os.fstat(file_fd).st_mode):
                    raise MigrationError("staged target is not a regular file: "+name)
                remaining=memoryview(data)
                while remaining:
                    try:written=os.write(file_fd,remaining)
                    except InterruptedError:continue
                    if written<=0:raise OSError("short write while staging "+name)
                    remaining=remaining[written:]
                os.fsync(file_fd)
            finally:os.close(file_fd)
            if _read_regular_file_at(directory_fd,name,MAX_SOURCE_FILE_BYTES,str(target/name))!=data:
                raise MigrationError("staged file digest mismatch")
        os.fsync(directory_fd)
    finally:os.close(directory_fd)

def stage_snapshot(output:Path,files:dict[str,bytes],metadata:dict,*,manifest:bytes|None=None)->Path:
    """Write a new inactive candidate, preserving all other directories."""
    if output.is_symlink() or not output.is_dir():
        raise MigrationError("staging destination must be an existing real directory")
    expected=snapshot_manifest(files,metadata)
    if manifest is not None and manifest!=expected:
        raise MigrationError("preflight manifest differs from staging manifest")
    target=Path(tempfile.mkdtemp(prefix="candidate-",dir=output))
    try:
        write_snapshot(target,files,expected)
    except BaseException:
        shutil.rmtree(target)
        raise
    return target

def migrate(source:Path,*,deployed:Path,output:Path|None=None):
    selected,metadata,lock_bytes=collect_sources(source)
    if "server.py" not in selected or sha256_bytes(selected["server.py"])!=metadata["server_sha256"]:
        raise MigrationError("selected server identity changed during preflight")
    if sha256_bytes(lock_bytes)!=metadata["source_runtime_freeze_sha256"]:
        raise MigrationError("selected source freeze identity changed during preflight")
    product_lock_bytes=load_product_lock(lock_bytes)
    metadata={**metadata,"runtime_requirements_sha256":sha256_bytes(product_lock_bytes)}
    deployed_manifest_sha=verify_deployed(deployed,selected)
    metadata={**metadata,"deployment_manifest_sha256":deployed_manifest_sha}
    print(f"MIGRATION PREFLIGHT PASS: {len(selected)} Python files, {len(metadata['selected_candidate_inputs'])} candidate-only modules, {len(EXCLUDED)} excluded module")
    print(f"Selector SHA-256: {EXPECTED_SELECTOR_SHA256}")
    print("Source deployment parity: PASS (actual deployed bytes and manifest)")
    print("Deployment manifest SHA-256: "+deployed_manifest_sha)
    check_runtime_toolchain()
    payload={**selected,"requirements.lock":product_lock_bytes}
    manifest=snapshot_manifest(payload,metadata)
    parsed_sources=compile_source_bytes(selected)
    count=validate_registrations(parsed_sources)
    print(f"REGISTRAR TABLE PASS: {count} local modules (static; no imports executed)")
    candidate=None
    if output is None:
        with tempfile.TemporaryDirectory(prefix="mcp-lab-runtime-check-") as temporary:
            stage=Path(temporary)
            write_snapshot(stage,payload,manifest)
            scan_secrets(stage)
    else:
        candidate=stage_snapshot(output,payload,metadata,manifest=manifest)
        try:
            scan_secrets(candidate)
        except BaseException:
            try:shutil.rmtree(candidate)
            except OSError as cleanup_error:
                print(f"WARNING: failed to remove rejected candidate {candidate}: {cleanup_error}",file=sys.stderr)
            raise
    if candidate is None:
        print("READ-ONLY CHECK PASS: source parity, pinned toolchain, syntax and Gitleaks")
        print("No runtime files, project state, image, service, tunnel profile or Git ref was changed.")
    else:
        print("CANDIDATE STAGE PASS: source parity, pinned toolchain, syntax and Gitleaks")
        print(f"STAGED INACTIVE CANDIDATE: {candidate.name}")
        print("SOURCE-MANIFEST SHA-256: "+sha256_bytes(manifest))
        print("Not accepted or installed; active runtime and Git are unchanged.")
    return 0

def main():
    parser=argparse.ArgumentParser(description="Run read-only source qualification inside the MCP Lab migration container")
    parser.add_argument("--source-root",type=Path,default=DEFAULT_SOURCE_ROOT)
    parser.add_argument("--deployed-root",type=Path,default=DEFAULT_DEPLOYED_ROOT)
    modes=parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--check",action="store_true",help="run read-only source qualification")
    modes.add_argument("--stage",action="store_true",help="copy qualified bytes to an inactive candidate under /migration")
    args=parser.parse_args()
    try:
        return migrate(args.source_root.expanduser(),deployed=args.deployed_root.expanduser(),output=Path("/migration") if args.stage else None)
    except (MigrationError,OSError,subprocess.SubprocessError,UnicodeError) as exc:
        print(f"MIGRATION HOLD: {exc}",file=sys.stderr)
        return 1

if __name__=="__main__":
    raise SystemExit(main())
