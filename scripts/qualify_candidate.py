"""Check an inactive runtime snapshot and compare offline MCP discovery."""
from __future__ import annotations
import argparse, asyncio, json, os, re, sys
from pathlib import Path
from migrate_runtime import (
    EXPECTED_SELECTOR_SHA256, EXPECTED_SERVER_SHA256, EXPECTED_PRODUCT_LOCK_SHA256,
    EXPECTED_IMPORTED_PYTHON_FILES, CANDIDATES, EXCLUDED, MigrationError,
    sha256_bytes, compile_source_bytes, validate_registrations, read_json_object, MANIFEST_NAME,
    _open_directory, _open_directory_at, _read_regular_file_at, _assert_pinned_directory,
)
from verify_runtime import CATALOGUE_FORMAT, VerificationError, catalogue_snapshot, verify

HEX=re.compile(r"[0-9a-f]{64}")
MODULE=re.compile(r"[A-Za-z_][A-Za-z0-9_]*\.py")
LIMIT=2*1024*1024

def check_candidate(root:Path,digest:str):
    if not HEX.fullmatch(digest):raise MigrationError("invalid expected manifest digest")
    root=Path(root)
    if not root.is_absolute():root=Path.cwd()/root
    if ".." in root.parts or not root.name:raise MigrationError("invalid candidate directory")
    parent_fd=_open_directory(root.parent)
    root_fd=None
    try:
        try:root_fd=_open_directory_at(parent_fd,root.name,str(root))
        except MigrationError as exc:raise MigrationError("invalid candidate directory") from exc
        before=os.fstat(root_fd)
        raw=_read_regular_file_at(root_fd,MANIFEST_NAME,LIMIT,str(root/MANIFEST_NAME))
        if sha256_bytes(raw)!=digest:raise MigrationError("manifest digest mismatch")
        manifest=read_json_object(raw)
        expected={"schema_version":1,"selector_sha256":EXPECTED_SELECTOR_SHA256,
            "server_sha256":EXPECTED_SERVER_SHA256,"runtime_requirements_sha256":EXPECTED_PRODUCT_LOCK_SHA256,
            "imported_python_file_count":EXPECTED_IMPORTED_PYTHON_FILES}
        if any(type(manifest.get(k)) is not type(v) or manifest[k]!=v for k,v in expected.items()):
            raise MigrationError("source checkpoint mismatch")
        deployment_digest=manifest.get("deployment_manifest_sha256")
        if not isinstance(deployment_digest,str) or not HEX.fullmatch(deployment_digest):
            raise MigrationError("missing or invalid deployment parity digest")
        files=manifest.get("files")
        if not isinstance(files,dict) or len(files)!=EXPECTED_IMPORTED_PYTHON_FILES+1:
            raise MigrationError("unexpected source inventory size")
        if files.get("server.py")!=EXPECTED_SERVER_SHA256 or files.get("requirements.lock")!=EXPECTED_PRODUCT_LOCK_SHA256:
            raise MigrationError("server or lock digest mismatch")
        if set(files)&EXCLUDED:raise MigrationError("excluded source file")
        if not set(CANDIDATES)<=set(files):raise MigrationError("missing selector-required candidate module")
        if any((name!="requirements.lock" and not MODULE.fullmatch(name)) or
               not isinstance(value,str) or not HEX.fullmatch(value) for name,value in files.items()):
            raise MigrationError("invalid file inventory")
        if set(os.listdir(root_fd))!=set(files)|{MANIFEST_NAME}:
            raise MigrationError("unexpected or missing candidate files")
        captured={}
        for name,value in sorted(files.items()):
            data=_read_regular_file_at(root_fd,name,LIMIT,str(root/name))
            if sha256_bytes(data)!=value:
                raise MigrationError("candidate file digest mismatch: "+name)
            if name.endswith(".py"):captured[name]=data
        _assert_pinned_directory(parent_fd,root.name,root_fd,before,"candidate directory")
        parsed_sources=compile_source_bytes(captured)
        validate_registrations(root,parsed_sources)
        return manifest
    finally:
        if root_fd is not None:os.close(root_fd)
        os.close(parent_fd)

def validated_catalogue(report,role):
    if (report.get("status")!="PASS" or type(report.get("tools_called")) is not int
            or report["tools_called"]!=0):
        raise VerificationError(role+" must be a successful discovery-only report")
    if type(report.get("catalogue_format")) is not int or report["catalogue_format"]!=CATALOGUE_FORMAT:
        raise VerificationError(role+" catalogue format mismatch; recapture with the current verifier")
    rows=report.get("catalogue")
    if not isinstance(rows,list):raise VerificationError(role+" must include full catalogue")
    count=report.get("tool_count")
    if type(count) is not int or count not in (41,42) or len(rows)!=count:
        raise VerificationError("invalid "+role+" count")
    rows,digest=catalogue_snapshot(rows)
    if report.get("catalogue_sha256")!=digest:
        raise VerificationError("invalid "+role+" catalogue digest")
    return rows,digest

def compare_catalogues(baseline,observed):
    """Compare against the independently validated reference snapshot."""
    expected,digest=baseline
    actual,actual_digest=validated_catalogue(observed,"candidate")
    old={x["name"]:x for x in expected};new={x["name"]:x for x in actual}
    if old!=new:
        raise VerificationError("catalogue mismatch: missing="+str(sorted(old.keys()-new.keys()))+
            " extra="+str(sorted(new.keys()-old.keys()))+
            " changed="+str(sorted(k for k in old.keys()&new.keys() if old[k]!=new[k])))
    if actual_digest!=digest:raise VerificationError("catalogue digest mismatch")
    return digest

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=("check","verify"))
    parser.add_argument("root",type=Path)
    parser.add_argument("digest")
    parser.add_argument("--image-id")
    args=parser.parse_args()
    try:
        check_candidate(args.root,args.digest)
        if args.action=="check":
            print("CANDIDATE INTEGRITY PASS: "+args.digest)
            return 0
        if not args.image_id or not re.fullmatch(r"sha256:[0-9a-f]{64}",args.image_id):
            raise VerificationError("candidate image ID required")
        raw=sys.stdin.buffer.read(LIMIT+1)
        if len(raw)>LIMIT:raise VerificationError("baseline report too large")
        baseline=validated_catalogue(read_json_object(raw),"baseline")
        observed=asyncio.run(verify((sys.executable,str(args.root/"server.py")),30,len(baseline[0])))
        digest=compare_catalogues(baseline,observed)
        print(json.dumps({**observed,"source_manifest_sha256":args.digest,
              "candidate_image_id":args.image_id,"baseline_catalogue_sha256":digest,
              "acceptance_scope":"offline discovery only; no tool calls or promotion"},indent=2,sort_keys=True))
        return 0
    except (MigrationError,VerificationError,OSError,ValueError,TypeError,asyncio.TimeoutError) as exc:
        print("CANDIDATE HOLD: "+str(exc),file=sys.stderr)
        return 1

if __name__=="__main__":raise SystemExit(main())
