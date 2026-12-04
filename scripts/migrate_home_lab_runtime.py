#!/usr/bin/env python3
"""Copy the exact selector-defined MCP runtime into MCP Lab; never mutate the source."""
from __future__ import annotations
import argparse, hashlib, json, os, shutil, stat, subprocess, sys, tempfile
from pathlib import Path
from typing import Iterable

DEFAULT_SOURCE_ROOT=Path("/olympus/hermes-data/projects/Home_Lab/source")
EXPECTED_SELECTOR_SHA256="2dfea78bdec5bad9b6fecefda655b13f340197c710f7ec8447c1dccf2a61408c"
EXPECTED_SERVER_SHA256="bb5feeb374090cc8c487b6b0eef4bb4cf46748d010b9a7c8a361b8fc32845286"
EXPECTED_LOCK_SHA256="5ec9bc6a72d8aac3d8d6a72071bfade9f84dff49f07d17ebaa9a9982bf54fd11"
EXPECTED_RUNTIME_PYTHON_FILES=51
EXPECTED_IMPORTED_PYTHON_FILES=56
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
    flags=os.O_RDONLY|getattr(os,"O_CLOEXEC",0)|getattr(os,"O_NOFOLLOW",0)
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
    collision_allow=collision_allow or COLLISION_ALLOW;candidate_sources=[]
    for name in candidates:
        runtime_path=runtime_dir/name;candidate_path=candidates_dir/name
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
        try:compile(path.read_bytes(),str(path),"exec")
        except (SyntaxError,ValueError) as exc:raise MigrationError(f"Python syntax check failed for {path.name}: {exc}") from exc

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

def install_runtime(repository_root:Path,lock_path:Path):
    venv=repository_root/".venv";uv=shutil.which("uv")
    if uv:
        if not venv.exists():subprocess.run([uv,"venv","--python","3.12",str(venv)],cwd=repository_root,check=True)
        command=[uv,"pip","sync","--python",str(venv/"bin"/"python"),str(lock_path)]
    else:
        python=shutil.which("python3.12")
        if not python:raise MigrationError("Python 3.12 or uv is required")
        if not venv.exists():subprocess.run([python,"-m","venv",str(venv)],cwd=repository_root,check=True)
        command=[str(venv/"bin"/"python"),"-m","pip","install","-r",str(lock_path)]
    subprocess.run(command,cwd=repository_root,check=True)
    check=subprocess.run([str(venv/"bin"/"python"),"-c",
        "import importlib.metadata as m; import mcp.server.fastmcp; "
        "assert m.version('mcp')=='1.30.0'; assert m.version('pydantic')=='2.14.3'; "
        "print('RUNTIME DEPENDENCIES PASS: mcp=1.30.0 pydantic=2.14.3')"],
        cwd=repository_root,capture_output=True,text=True,check=False)
    if check.stdout:print(check.stdout.rstrip())
    if check.stderr:print(check.stderr.rstrip(),file=sys.stderr)
    if check.returncode!=0:raise MigrationError("runtime dependency/import qualification failed")

def write_new_file(destination:Path,data:bytes,created:list[Path]):
    if destination.exists():
        if destination.is_symlink() or not destination.is_file():raise MigrationError(f"destination is not a regular file: {destination}")
        if destination.read_bytes()!=data:raise MigrationError(f"destination already exists with different content: {destination}")
        return
    fd=os.open(destination,os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,"O_NOFOLLOW",0),0o644)
    try:
        with os.fdopen(fd,"wb") as handle:handle.write(data);handle.flush();os.fsync(handle.fileno())
    except Exception:
        try:destination.unlink()
        except FileNotFoundError:pass
        raise
    created.append(destination)

def git_run(root:Path,args:list[str],capture=True):
    return subprocess.run(["git",*args],cwd=root,capture_output=capture,text=True,check=False)

def prepare_publish(root:Path):
    if not (root/".git").exists():raise MigrationError("--publish requires a Git clone")
    branch=git_run(root,["branch","--show-current"]).stdout.strip()
    if branch!="feat/lean-runtime-migration":raise MigrationError(f"publish is restricted to feat/lean-runtime-migration, current branch is {branch!r}")
    remote=git_run(root,["remote","get-url","origin"]).stdout.strip()
    if "github.com:Joka-kun/mcp-lab" not in remote and "github.com/Joka-kun/mcp-lab" not in remote:
        raise MigrationError("origin must point to the private Joka-kun/mcp-lab repository")
    if git_run(root,["status","--porcelain"]).stdout.strip():raise MigrationError("Git worktree must be clean before migration publish")
    if not git_run(root,["config","user.name"]).stdout.strip() or not git_run(root,["config","user.email"]).stdout.strip():
        raise MigrationError("configure git user.name and user.email before using --publish")

def push_migration_branch(root:Path):
    head=git_run(root,["rev-parse","HEAD"]).stdout.strip()
    if not head:raise MigrationError("could not resolve local migration commit")
    pushed=git_run(root,["push","-u","origin","HEAD"])
    if pushed.returncode!=0:
        raise MigrationError(f"commit {head} exists locally but push failed; authenticate and run git push -u origin HEAD")
    print("PUSH PASS: feat/lean-runtime-migration")

def publish_runtime(root:Path,names:list[str]):
    paths=["runtime/requirements.lock","runtime/SOURCE-MANIFEST.json","runtime/TOOL-CATALOGUE.json",*[f"runtime/{name}" for name in names]]
    added=git_run(root,["add","--",*paths],capture=False)
    if added.returncode!=0:raise MigrationError("git add failed; no commit was created")
    staged=git_run(root,["diff","--cached","--quiet"])
    if staged.returncode==0:
        print("RUNTIME ALREADY COMMITTED: no new files to publish")
        # A previous attempt may have committed successfully but failed to push.
        # Always retry the push so the migration command is safe to re-run.
        push_migration_branch(root)
        return
    if staged.returncode!=1:raise MigrationError("could not inspect staged migration diff")
    result=subprocess.run(["gitleaks","git","--pre-commit","--staged","--redact","--no-banner",str(root)],
        capture_output=True,text=True,check=False)
    if result.stdout:print(result.stdout.rstrip())
    if result.stderr:print(result.stderr.rstrip(),file=sys.stderr)
    if result.returncode!=0:raise MigrationError("staged secret scan failed; review staged files before committing")
    if git_run(root,["diff","--cached","--check"]).returncode!=0:raise MigrationError("git diff --cached --check failed")
    if git_run(root,["commit","-m","feat(runtime): import canonical MCP runtime baseline"]).returncode!=0:
        raise MigrationError("Git commit failed; staged files were left for inspection")
    head=git_run(root,["rev-parse","HEAD"]).stdout.strip();print(f"COMMIT CREATED: {head}")
    push_migration_branch(root)

def verify_imported_runtime(root:Path,created:list[Path]):
    python=root/".venv"/"bin"/"python";verifier=root/"scripts"/"verify_runtime.py"
    if not python.is_file() or not verifier.is_file():
        raise MigrationError("cannot run MCP acceptance: isolated runtime or verifier is missing")
    command=[str(python),str(root/"runtime"/"server.py")]
    try:
        result=subprocess.run([str(python),str(verifier),"--command-json",json.dumps(command),
            "--redact-env","CONTROL_PLANE_API_KEY","--include-catalogue","--timeout","30"],
            cwd=root,capture_output=True,text=True,timeout=150,check=False)
    except subprocess.TimeoutExpired as exc:
        raise MigrationError("imported MCP runtime exceeded the 150-second acceptance deadline") from exc
    if result.stderr:print(result.stderr.rstrip(),file=sys.stderr)
    if result.returncode!=0:raise MigrationError("imported runtime failed read-only MCP initialize/tools/list acceptance; nothing was committed")
    try:report=json.loads(result.stdout)
    except json.JSONDecodeError as exc:raise MigrationError("MCP verifier did not return a clean JSON acceptance report") from exc
    if not isinstance(report,dict):
        raise MigrationError("MCP verifier returned an invalid acceptance report")
    digest=report.get("catalogue_sha256")
    names=report.get("tool_names")
    catalogue=report.get("catalogue")
    count=report.get("tool_count")
    if (report.get("status")!="PASS" or count not in (41,42)
        or report.get("tools_called")!=0 or not isinstance(digest,str) or len(digest)!=64
        or any(char not in "0123456789abcdef" for char in digest)
        or not isinstance(names,list) or len(names)!=count
        or not isinstance(catalogue,list) or len(catalogue)!=count
        or [row.get("name") for row in catalogue if isinstance(row,dict)]!=names):
        raise MigrationError("imported runtime did not satisfy the 41/42-tool read-only acceptance contract")
    source_manifest=root/"runtime"/"SOURCE-MANIFEST.json"
    if not source_manifest.is_file():raise MigrationError("source manifest is missing; cannot bind the catalogue snapshot to the imported runtime")
    snapshot={
        "schema_version":1,"source_manifest_sha256":sha256_bytes(read_regular_file(source_manifest)),
        "server_name":report.get("server_name"),"server_version":report.get("server_version"),
        "protocol_version":report.get("protocol_version"),"tool_count":count,
        "catalogue_sha256":digest,"tool_names":names,"tools":catalogue,"tools_called":0
    }
    snapshot_bytes=(json.dumps(snapshot,indent=2,sort_keys=True,ensure_ascii=False)+"\n").encode("utf-8")
    with tempfile.TemporaryDirectory(prefix="mcp-lab-catalogue-stage-") as temporary:
        (Path(temporary)/"TOOL-CATALOGUE.json").write_bytes(snapshot_bytes)
        scan_secrets(Path(temporary))
    write_new_file(root/"runtime"/"TOOL-CATALOGUE.json",snapshot_bytes,created)
    print(f"READ-ONLY MCP ACCEPTANCE PASS: {count} tools; catalogue SHA-256 {digest}")
    print("TOOL CATALOGUE SNAPSHOT: runtime/TOOL-CATALOGUE.json")
    return report

def migrate(root:Path,source:Path,*,apply:bool,install:bool,publish:bool):
    if publish and not apply:raise MigrationError("--publish requires --apply")
    if publish and not install:raise MigrationError("--publish requires --install so the imported MCP server can be verified before commit")
    if install and not apply:raise MigrationError("--install requires --apply")
    if publish:prepare_publish(root)
    selector,lock_bytes,server_bytes=verify_selector(source)
    selected,metadata=collect_sources(source)
    if sha256_bytes(server_bytes)!=metadata["server_sha256"]:raise MigrationError("server identity changed during preflight")
    print(f"MIGRATION PREFLIGHT PASS: {len(selected)} Python files, {len(metadata['selected_candidate_inputs'])} candidate-only modules, {len(EXCLUDED)} excluded module")
    print(f"Selector SHA-256: {EXPECTED_SELECTOR_SHA256}")
    print("Source deployment parity: PASS (read-only selector --check)")
    check_runtime_toolchain()
    with tempfile.TemporaryDirectory(prefix="mcp-lab-runtime-stage-") as temporary:
        stage=Path(temporary)
        for name,data in selected.items():(stage/name).write_bytes(data)
        (stage/"requirements.lock").write_bytes(lock_bytes)
        manifest=(json.dumps(metadata,indent=2,sort_keys=True)+"\n").encode()
        (stage/"SOURCE-MANIFEST.json").write_bytes(manifest)
        compile_sources(stage);scan_secrets(stage)
        if not apply:
            print("DRY RUN PASS: source parity, toolchain, syntax and Gitleaks checks completed")
            print("DRY RUN ONLY: no runtime files, venv, services, tunnel profiles or Git commits were changed")
            return 0
        if install:install_runtime(root,stage/"requirements.lock")
        destination=root/"runtime"
        if destination.is_symlink():raise MigrationError("runtime destination must not be a symlink")
        destination.mkdir(parents=True,exist_ok=True);created=[]
        try:
            for name in sorted(selected):write_new_file(destination/name,selected[name],created)
            write_new_file(destination/"requirements.lock",lock_bytes,created)
            write_new_file(destination/"SOURCE-MANIFEST.json",manifest,created)
        except Exception:
            for path in reversed(created):
                try:path.unlink()
                except OSError:pass
            raise
    if install:
        try:verify_imported_runtime(root,created)
        except (MigrationError,OSError):
            for path in reversed(created):
                try:path.unlink()
                except OSError:pass
            raise
    print(f"RUNTIME IMPORT PASS: {len(selected)} Python files copied; source tree left untouched")
    print("No project indexes, registries, secrets, tunnel profiles, services or system state were copied.")
    if publish:publish_runtime(root,sorted(selected))
    else:print("No Git commit or push performed. Review runtime/ before publishing.")
    return 0

def main():
    parser=argparse.ArgumentParser(description="Import the exact deployed MCP runtime into MCP Lab")
    parser.add_argument("--source-root",type=Path,default=DEFAULT_SOURCE_ROOT)
    parser.add_argument("--apply",action="store_true",help="perform the copy; default is read-only preflight")
    parser.add_argument("--install",action="store_true",help="create .venv and sync pinned runtime dependencies")
    parser.add_argument("--publish",action="store_true",help="commit only runtime files and push the migration branch")
    args=parser.parse_args();root=Path(__file__).resolve().parents[1]
    try:return migrate(root,args.source_root.expanduser().resolve(),apply=args.apply,install=args.install,publish=args.publish)
    except (MigrationError,OSError,subprocess.CalledProcessError,UnicodeError) as exc:
        print(f"MIGRATION HOLD: {exc}",file=sys.stderr);return 1

if __name__=="__main__":raise SystemExit(main())
