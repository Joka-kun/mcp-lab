"""Check an inactive runtime snapshot and compare offline MCP discovery."""
from __future__ import annotations
import argparse, asyncio, json, re, sys
from pathlib import Path
from migrate_runtime import (
    EXPECTED_SELECTOR_SHA256, EXPECTED_SERVER_SHA256, EXPECTED_LOCK_SHA256,
    EXPECTED_IMPORTED_PYTHON_FILES, EXCLUDED, MigrationError, read_regular_file,
    sha256_bytes, compile_sources, validate_registrations,
)
from verify_runtime import CATALOGUE_FORMAT, VerificationError, catalogue_snapshot, verify

HEX=re.compile(r"[0-9a-f]{64}")
MODULE=re.compile(r"[A-Za-z_][A-Za-z0-9_]*\.py")
MANIFEST="SOURCE-MANIFEST.json"
LIMIT=2*1024*1024

def unique_object(pairs):
    result={}
    for key,value in pairs:
        if key in result:raise MigrationError("duplicate JSON key")
        result[key]=value
    return result

def read_json(raw:bytes):
    obj=json.loads(raw,object_pairs_hook=unique_object)
    if not isinstance(obj,dict):raise MigrationError("expected a JSON object")
    return obj

def check_candidate(root:Path,digest:str):
    if not HEX.fullmatch(digest):raise MigrationError("invalid expected manifest digest")
    if root.is_symlink() or not root.is_dir():raise MigrationError("invalid candidate directory")
    raw=read_regular_file(root/MANIFEST,LIMIT)
    if sha256_bytes(raw)!=digest:raise MigrationError("manifest digest mismatch")
    manifest=read_json(raw)
    expected={"schema_version":1,"selector_sha256":EXPECTED_SELECTOR_SHA256,
        "server_sha256":EXPECTED_SERVER_SHA256,"runtime_requirements_sha256":EXPECTED_LOCK_SHA256,
        "imported_python_file_count":EXPECTED_IMPORTED_PYTHON_FILES}
    if any(manifest.get(k)!=v for k,v in expected.items()):raise MigrationError("source checkpoint mismatch")
    files=manifest.get("files")
    if not isinstance(files,dict) or len(files)!=EXPECTED_IMPORTED_PYTHON_FILES+1:
        raise MigrationError("unexpected source inventory size")
    if files.get("server.py")!=EXPECTED_SERVER_SHA256 or files.get("requirements.lock")!=EXPECTED_LOCK_SHA256:
        raise MigrationError("server or lock digest mismatch")
    if set(files)&EXCLUDED:raise MigrationError("excluded source file")
    if any((name!="requirements.lock" and not MODULE.fullmatch(name)) or
           not isinstance(value,str) or not HEX.fullmatch(value) for name,value in files.items()):
        raise MigrationError("invalid file inventory")
    if {p.name for p in root.iterdir()}!=set(files)|{MANIFEST}:
        raise MigrationError("unexpected or missing candidate files")
    for name,value in sorted(files.items()):
        if sha256_bytes(read_regular_file(root/name))!=value:
            raise MigrationError("candidate file digest mismatch: "+name)
    compile_sources(root)
    validate_registrations(root)
    return manifest

def compare_catalogues(baseline,observed):
    if baseline.get("status")!="PASS" or baseline.get("tools_called")!=0:
        raise VerificationError("baseline must be a successful discovery-only report")
    if baseline.get("catalogue_format")!=CATALOGUE_FORMAT:
        raise VerificationError("baseline catalogue format mismatch; recapture with the current verifier")
    rows=baseline.get("catalogue")
    if not isinstance(rows,list):raise VerificationError("baseline must include full catalogue")
    expected,digest=catalogue_snapshot(rows)
    if len(expected) not in (41,42) or baseline.get("tool_count")!=len(expected) or baseline.get("catalogue_sha256")!=digest:
        raise VerificationError("invalid baseline count or catalogue digest")
    actual,actual_digest=catalogue_snapshot(observed["catalogue"])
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
        baseline=read_json(raw)
        observed=asyncio.run(verify((sys.executable,str(args.root/"server.py")),30,None))
        digest=compare_catalogues(baseline,observed)
        print(json.dumps({**observed,"source_manifest_sha256":args.digest,
              "candidate_image_id":args.image_id,"baseline_catalogue_sha256":digest,
              "acceptance_scope":"offline discovery only; no tool calls or promotion"},indent=2,sort_keys=True))
        return 0
    except (MigrationError,VerificationError,OSError,ValueError,TypeError,asyncio.TimeoutError) as exc:
        print("CANDIDATE HOLD: "+str(exc),file=sys.stderr)
        return 1

if __name__=="__main__":raise SystemExit(main())
