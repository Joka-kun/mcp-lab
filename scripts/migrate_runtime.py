#!/usr/bin/env python3
"""Copy the exact selector-defined MCP runtime into MCP Lab; never mutate the source."""
from __future__ import annotations
import argparse, ast, hashlib, json, os, shutil, stat, subprocess, sys, tempfile
from pathlib import Path
from typing import Iterable

DEFAULT_SOURCE_ROOT=Path(os.environ.get("MCP_LAB_SOURCE_ROOT","/source"))
EXPECTED_SELECTOR_SHA256="2dfea78bdec5bad9b6fecefda655b13f340197c710f7ec8447c1dccf2a61408c"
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
    result=subprocess.run(["bash",str(selector),"--check"],cwd=source_root.parent,
        capture_output=True,text=True,timeout=120,check=False)
    if result.stdout:print(result.stdout.rstrip())
    if result.stderr:print(result.stderr.rstrip(),file=sys.stderr)
    if result.returncode!=0:raise MigrationError("read-only deployment parity check failed; no files were copied")
    return selector,lock_bytes,server_bytes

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
    selected={};source_hashes={}
    for path in runtime_paths:
        if path.name in excluded:continue
        data=read_regular_file(path);selected[path.name]=data;source_hashes[path.name]=sha256_bytes(data)
    collision_allow=COLLISION_ALLOW if collision_allow is None else collision_allow;candidate_sources=[]
    for name in candidates:
        runtime_path=runtime_dir/name;candidate_path=candidates_dir/name
        if runtime_path.is_symlink() or candidate_path.is_symlink():raise MigrationError(f"symlinked candidate input: {name}")
        runtime_exists=runtime_path.exists();candidate_exists=candidate_path.exists()
        if not runtime_exists and not candidate_exists:raise MigrationError(f"selected candidate is missing from both source roots: {name}")
        if runtime_exists:
            runtime_data=read_regular_file(runtime_path)
            if candidate_exists:
                candidate_data=read_regular_file(candidate_path)
                if runtime_data!=candidate_data:
                    expected=collision_allow.get(name)
                    actual=(sha256_bytes(runtime_data)[:12],sha256_bytes(candidate_data)[:12])
                    if expected is None or actual!=expected:
                        raise MigrationError(f"unreviewed basename collision for {name}: runtime={actual[0]} candidate={actual[1]}")
                selected[name]=runtime_data;source_hashes[name]=sha256_bytes(runtime_data)
            else:selected[name]=runtime_data;source_hashes[name]=sha256_bytes(runtime_data)
        else:
            data=read_regular_file(candidate_path);selected[name]=data
            source_hashes[name]=sha256_bytes(data);candidate_sources.append(name)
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
      "files":dict(sorted(source_hashes.items())),
      "state_policy":"project indexes, registries, databases, secrets, logs and service state are intentionally not copied"}
    return selected,metadata

def scan_secrets(stage:Path):
    gitleaks=shutil.which("gitleaks")
    if not gitleaks:raise MigrationError("gitleaks is required; install the pinned v8.30.1 binary first")
    version=subprocess.run([gitleaks,"version"],capture_output=True,text=True,check=False)
    version_text=(version.stdout or version.stderr).strip()
    if version.returncode!=0 or "8.30.1" not in version_text:
        raise MigrationError("expected Gitleaks 8.30.1, found "+(version_text or "unknown"))
    result=subprocess.run([gitleaks,"dir","--redact","--no-banner",str(stage)],capture_output=True,text=True,check=False)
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
    uv=shutil.which("uv")
    if uv:
        result=subprocess.run([uv,"--version"],capture_output=True,text=True,check=False)
        version=(result.stdout or result.stderr).strip()
        if result.returncode!=0 or not version.startswith("uv "):
            raise MigrationError("uv is present but its version check failed")
        print(f"BUILD TOOLCHAIN PASS: {version}")
        return
    python=shutil.which("python3.12")
    if not python:raise MigrationError("Python 3.12 or uv is required for the runtime migration")
    result=subprocess.run([python,"--version"],capture_output=True,text=True,check=False)
    version=(result.stdout or result.stderr).strip()
    if result.returncode!=0 or not version.startswith("Python 3.12."):
        raise MigrationError("the available interpreter is not Python 3.12")
    print(f"BUILD TOOLCHAIN PASS: {version}")

def stage_snapshot(output:Path,files:dict[str,bytes],metadata:dict)->Path:
    """Write a new, inactive candidate only; the manifest is the completion marker."""
    if output.is_symlink() or not output.is_dir():
        raise MigrationError("staging destination must be an existing real directory")
    for name in files:
        if Path(name).name!=name or name in {"",".","..","SOURCE-MANIFEST.json"}:
            raise MigrationError("invalid staging basename")
    manifest=dict(metadata)
    manifest["files"]={name:sha256_bytes(data) for name,data in sorted(files.items())}
    target=Path(tempfile.mkdtemp(prefix="candidate-",dir=output))
    try:
        for name,data in sorted(files.items()):
            with (target/name).open("xb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            if sha256_bytes(read_regular_file(target/name))!=manifest["files"][name]:
                raise MigrationError("staged file digest mismatch")
        with (target/"SOURCE-MANIFEST.json").open("x",encoding="utf-8") as handle:
            handle.write(json.dumps(manifest,indent=2,sort_keys=True)+"\n")
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        shutil.rmtree(target)
        raise
    return target

def migrate(root:Path,source:Path,*,output:Path|None=None):
    selector,lock_bytes,server_bytes=verify_selector(source)
    selected,metadata=collect_sources(source)
    if selected.get("server.py")!=server_bytes or sha256_bytes(server_bytes)!=metadata["server_sha256"]:
        raise MigrationError("selected server identity changed during preflight")
    if sha256_bytes(lock_bytes)!=metadata["runtime_requirements_sha256"]:
        raise MigrationError("selected dependency lock identity changed during preflight")
    print(f"MIGRATION PREFLIGHT PASS: {len(selected)} Python files, {len(metadata['selected_candidate_inputs'])} candidate-only modules, {len(EXCLUDED)} excluded module")
    print(f"Selector SHA-256: {EXPECTED_SELECTOR_SHA256}")
    print("Source deployment parity: PASS (read-only selector --check)")
    check_runtime_toolchain()
    with tempfile.TemporaryDirectory(prefix="mcp-lab-runtime-check-") as temporary:
        stage=Path(temporary)
        for name,data in selected.items():
            (stage/name).write_bytes(data)
        (stage/"requirements.lock").write_bytes(lock_bytes)
        payload={**selected,"requirements.lock":lock_bytes}
        metadata={**metadata,"files":{name:sha256_bytes(data) for name,data in sorted(payload.items())}}
        (stage/"SOURCE-MANIFEST.json").write_text(json.dumps(metadata,indent=2,sort_keys=True)+"\n",encoding="utf-8")
        compile_sources(stage)
        count=validate_registrations(stage)
        print(f"REGISTRAR TABLE PASS: {count} local modules (static; no imports executed)")
        scan_secrets(stage)
    print("READ-ONLY CHECK PASS: source parity, pinned toolchain, syntax and Gitleaks")
    if output is not None:
        candidate=stage_snapshot(output,payload,metadata)
        print(f"STAGED INACTIVE CANDIDATE: {candidate.name}")
        print("SOURCE-MANIFEST SHA-256: "+sha256_bytes(read_regular_file(candidate/"SOURCE-MANIFEST.json")))
        print("Not accepted or installed; active runtime and Git are unchanged.")
    else:
        print("No runtime files, project state, image, service, tunnel profile or Git ref was changed.")
    return 0

def main():
    parser=argparse.ArgumentParser(description="Run read-only source qualification inside the MCP Lab migration container")
    parser.add_argument("--source-root",type=Path,default=DEFAULT_SOURCE_ROOT)
    modes=parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--check",action="store_true",help="run read-only source qualification")
    modes.add_argument("--stage",action="store_true",help="copy qualified bytes to an inactive candidate under /migration")
    args=parser.parse_args()
    root=Path(__file__).resolve().parents[1]
    try:
        return migrate(root,args.source_root.expanduser().resolve(),output=Path("/migration") if args.stage else None)
    except (MigrationError,OSError,subprocess.SubprocessError,UnicodeError) as exc:
        print(f"MIGRATION HOLD: {exc}",file=sys.stderr)
        return 1

if __name__=="__main__":
    raise SystemExit(main())
