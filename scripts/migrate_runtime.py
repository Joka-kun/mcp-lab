#!/usr/bin/env python3
"""Copy the exact selector-defined MCP runtime into MCP Lab; never mutate the source."""
from __future__ import annotations
import argparse, ast, hashlib, json, os, shutil, stat, subprocess, sys, tempfile
from pathlib import Path
from typing import Iterable

DEFAULT_SOURCE_ROOT=Path(os.environ.get("MCP_LAB_SOURCE_ROOT","/source"))
DEFAULT_DEPLOYED_ROOT=Path(os.environ.get("MCP_LAB_DEPLOYED_ROOT","/deployed"))
EXPECTED_DEPLOYED_VERSIONS={"python":"3.12.3","mcp":"1.30.0","pydantic":"2.14.3"}
EXPECTED_SELECTOR_SHA256="b69e869481ae2dec583b14d26e0b2e206e98af4ce1e935195e93b3b73e960910"
EXPECTED_SERVER_SHA256="bb5feeb374090cc8c487b6b0eef4bb4cf46748d010b9a7c8a361b8fc32845286"
EXPECTED_LOCK_SHA256="5ec9bc6a72d8aac3d8d6a72071bfade9f84dff49f07d17ebaa9a9982bf54fd11"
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

def read_regular_file(path:Path,max_bytes:int=MAX_SOURCE_FILE_BYTES)->bytes:
    if path.is_symlink():raise MigrationError(f"symlink is not allowed in migration input: {path.name}")
    flags=os.O_RDONLY|getattr(os,"O_CLOEXEC",0)|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0)
    try:fd=os.open(path,flags)
    except OSError as exc:raise MigrationError(f"cannot open source file safely: {path}") from exc
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):raise MigrationError(f"source is not a regular file: {path.name}")
        if info.st_size>max_bytes:raise MigrationError(f"source file exceeds {max_bytes} bytes: {path.name}")
        with os.fdopen(fd,"rb") as handle:
            fd=-1;data=handle.read(max_bytes+1)
    finally:
        if fd>=0:os.close(fd)
    if len(data)>max_bytes:raise MigrationError(f"source file exceeds {max_bytes} bytes: {path.name}")
    return data

def verify_selector(source_root:Path):
    for directory in ("deployment","runtime","candidates"):
        if (source_root/directory).is_symlink():raise MigrationError(f"symlinked source directory: {directory}")
    selector=source_root/"deployment"/"deploy_runtime_20261130.sh"
    lock=source_root/"runtime-requirements.lock.txt";server=source_root/"runtime"/"server.py"
    selector_bytes=read_regular_file(selector,128*1024)
    lock_bytes=read_regular_file(lock,128*1024);server_bytes=read_regular_file(server)
    if sha256_bytes(selector_bytes)!=EXPECTED_SELECTOR_SHA256:
        raise MigrationError("deployment selector changed since the reviewed checkpoint; stop and re-review it")
    if sha256_bytes(lock_bytes)!=EXPECTED_LOCK_SHA256:
        raise MigrationError("runtime dependency lock changed since the reviewed checkpoint; stop and re-review it")
    if sha256_bytes(server_bytes)!=EXPECTED_SERVER_SHA256:
        raise MigrationError("canonical server.py changed since the reviewed checkpoint; stop and re-review it")
    selector_text=selector_bytes.decode("utf-8")
    markers=[*CANDIDATES,*EXCLUDED,"homelab_scoped_router_candidate.py:1cf70937d65e:58eee02245e6"]
    missing=[marker for marker in markers if marker not in selector_text]
    if missing:raise MigrationError("selector contents do not match the reviewed module set: "+", ".join(missing))
    return lock_bytes,server_bytes

def collect_sources(source_root:Path,*,expected_runtime_count:int=EXPECTED_RUNTIME_PYTHON_FILES,
    candidates:Iterable[str]=CANDIDATES,excluded:frozenset[str]=EXCLUDED,
    collision_allow:dict[str,tuple[str,str]]|None=None,
    expected_imported_count:int=EXPECTED_IMPORTED_PYTHON_FILES):
    runtime_dir=source_root/"runtime";candidates_dir=source_root/"candidates"
    if runtime_dir.is_symlink() or candidates_dir.is_symlink():raise MigrationError("runtime and candidates roots must not be symlinks")
    if not runtime_dir.is_dir() or not candidates_dir.is_dir():raise MigrationError("runtime or candidates source directory is missing")
    runtime_paths=sorted(path for path in runtime_dir.iterdir() if path.name.endswith(".py"))
    if len(runtime_paths)!=expected_runtime_count:
        raise MigrationError(f"runtime module count changed: expected {expected_runtime_count}, found {len(runtime_paths)}")
    selected={}
    for path in runtime_paths:
        if path.name in excluded:continue
        selected[path.name]=read_regular_file(path)
    collision_allow=COLLISION_ALLOW if collision_allow is None else collision_allow;candidate_sources=[]
    for name in candidates:
        runtime_path=runtime_dir/name;candidate_path=candidates_dir/name
        if runtime_path.is_symlink() or candidate_path.is_symlink():raise MigrationError(f"symlinked candidate input: {name}")
        runtime_exists=name in selected;candidate_exists=candidate_path.exists()
        if runtime_path.exists()!=runtime_exists:
            raise MigrationError(f"runtime candidate inventory changed during selection: {name}")
        if not runtime_exists and not candidate_exists:raise MigrationError(f"selected candidate is missing from both source roots: {name}")
        if runtime_exists:
            runtime_data=selected[name]
            if candidate_exists:
                candidate_data=read_regular_file(candidate_path)
                if runtime_data!=candidate_data:
                    expected=collision_allow.get(name)
                    actual=(sha256_bytes(runtime_data)[:12],sha256_bytes(candidate_data)[:12])
                    if expected is None or actual!=expected:
                        raise MigrationError(f"unreviewed basename collision for {name}: runtime={actual[0]} candidate={actual[1]}")
        else:
            selected[name]=read_regular_file(candidate_path)
            candidate_sources.append(name)
    if len(selected)!=expected_imported_count:
        raise MigrationError(f"selected runtime size changed: expected {expected_imported_count}, found {len(selected)}")
    if set(selected)&set(excluded):raise MigrationError("an explicitly excluded module entered the migration set")
    metadata={"schema_version":1,"source_kind":"selector-defined canonical MCP runtime",
      "selector":"deployment/deploy_runtime_20261130.sh","selector_sha256":EXPECTED_SELECTOR_SHA256,
      "server_sha256":EXPECTED_SERVER_SHA256,"runtime_requirements_sha256":EXPECTED_LOCK_SHA256,
      "runtime_python_file_count":expected_runtime_count,"imported_python_file_count":len(selected),
      "excluded_files":sorted(excluded),"selected_candidate_inputs":candidate_sources,
      "collision_resolution":{name:{"runtime_sha256_prefix":v[0],"candidate_sha256_prefix":v[1],"selected":"runtime"}
        for name,v in sorted(collision_allow.items()) if name in selected},
      "state_policy":"project indexes, registries, databases, secrets, logs and service state are intentionally not copied"}
    return selected,metadata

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
    """Compare actual deployed bytes and manifest against the selected source."""
    if deployed.is_symlink() or not deployed.is_dir():
        raise MigrationError("deployed runtime must be a real directory")
    raw=read_regular_file(deployed/"deployment_sha256.json",256*1024)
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
    present={path.name for path in deployed.iterdir() if path.name.endswith(".py")}
    errors=[]
    if set(expected)!=set(recorded):
        errors.append("deployment manifest does not match selected source hashes: missing="+
            repr(sorted(set(expected)-set(recorded)))+" extra="+repr(sorted(set(recorded)-set(expected))))
    if present!=set(expected):
        errors.append("deployed Python inventory mismatch: missing="+repr(sorted(set(expected)-present))+
            " extra="+repr(sorted(present-set(expected))))
    # Compare only expected files. Never open extra, unadmitted files.
    source_drift=[];deployed_drift=[];manifest_drift=[];all_different=[];unrecorded_drift=[]
    for name in sorted(set(expected)&present):
        source_hash=expected[name]
        recorded_hash=recorded.get(name)
        deployed_hash=sha256_bytes(read_regular_file(deployed/name))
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
    if errors:raise MigrationError("; ".join(errors))
    return sha256_bytes(raw)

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

def compile_sources(stage:Path):
    for path in sorted(stage.glob("*.py")):
        try:compile(read_regular_file(path),str(path),"exec")
        except (SyntaxError,ValueError) as exc:raise MigrationError(f"Python syntax check failed for {path.name}: {exc}") from exc

def validate_registrations(stage:Path)->int:
    """Check the pinned runtime's literal dynamic registrar table without importing code."""
    try:
        tree=ast.parse(read_regular_file(stage/"server.py"),filename="server.py")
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
        path=stage/(module+".py")
        if not path.is_file():raise MigrationError("missing registrar module: "+module)
        try:
            module_tree=ast.parse(read_regular_file(path),filename=path.name)
        except (SyntaxError,ValueError) as exc:
            raise MigrationError("invalid registrar source: "+module) from exc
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
    # The completion marker is written only after every payload file is verified.
    for name,data in [*sorted(files.items()),(MANIFEST_NAME,manifest)]:
        with (target/name).open("xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if read_regular_file(target/name)!=data:
            raise MigrationError("staged file digest mismatch")
    fd=os.open(target,os.O_RDONLY|getattr(os,"O_DIRECTORY",0))
    try:os.fsync(fd)
    finally:os.close(fd)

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
    lock_bytes,server_bytes=verify_selector(source)
    selected,metadata=collect_sources(source)
    if selected.get("server.py")!=server_bytes or sha256_bytes(server_bytes)!=metadata["server_sha256"]:
        raise MigrationError("selected server identity changed during preflight")
    if sha256_bytes(lock_bytes)!=metadata["runtime_requirements_sha256"]:
        raise MigrationError("selected dependency lock identity changed during preflight")
    deployed_manifest_sha=verify_deployed(deployed,selected)
    metadata={**metadata,"deployment_manifest_sha256":deployed_manifest_sha}
    print(f"MIGRATION PREFLIGHT PASS: {len(selected)} Python files, {len(metadata['selected_candidate_inputs'])} candidate-only modules, {len(EXCLUDED)} excluded module")
    print(f"Selector SHA-256: {EXPECTED_SELECTOR_SHA256}")
    print("Source deployment parity: PASS (actual deployed bytes and manifest)")
    print("Deployment manifest SHA-256: "+deployed_manifest_sha)
    check_runtime_toolchain()
    payload={**selected,"requirements.lock":lock_bytes}
    manifest=snapshot_manifest(payload,metadata)
    with tempfile.TemporaryDirectory(prefix="mcp-lab-runtime-check-") as temporary:
        stage=Path(temporary)
        write_snapshot(stage,payload,manifest)
        compile_sources(stage)
        count=validate_registrations(stage)
        print(f"REGISTRAR TABLE PASS: {count} local modules (static; no imports executed)")
        scan_secrets(stage)
    print("READ-ONLY CHECK PASS: source parity, pinned toolchain, syntax and Gitleaks")
    if output is not None:
        candidate=stage_snapshot(output,payload,metadata,manifest=manifest)
        print(f"STAGED INACTIVE CANDIDATE: {candidate.name}")
        print("SOURCE-MANIFEST SHA-256: "+sha256_bytes(read_regular_file(candidate/"SOURCE-MANIFEST.json")))
        print("Not accepted or installed; active runtime and Git are unchanged.")
    else:
        print("No runtime files, project state, image, service, tunnel profile or Git ref was changed.")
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
        return migrate(args.source_root.expanduser().resolve(),deployed=args.deployed_root.expanduser().resolve(),output=Path("/migration") if args.stage else None)
    except (MigrationError,OSError,subprocess.SubprocessError,UnicodeError) as exc:
        print(f"MIGRATION HOLD: {exc}",file=sys.stderr)
        return 1

if __name__=="__main__":
    raise SystemExit(main())
