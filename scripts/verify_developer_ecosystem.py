#!/usr/bin/env python3
"""Run real upstream Developer Ecosystem workflows in an isolated CI environment."""
from __future__ import annotations
import argparse, hashlib, json, os, re, subprocess, sys, tempfile
from pathlib import Path
from typing import Any

BEADS_ID = re.compile(r"\b[a-z][a-z0-9]*(?:-[a-z0-9]+)+(?:\.[0-9]+)*\b", re.IGNORECASE)
KNOWN_SOURCE = "apps/control-plane/src/mcp_lab_control/config.py"
KNOWN_SYMBOL = "MCPConfig"
SUPERPOWERS_COMMIT = "22f0b463e7a5e579904dd6211a520321035526f7"

def run(argv, *, cwd=None, env=None, input_text=None, timeout=180):
    completed = subprocess.run([str(x) for x in argv], cwd=str(cwd) if cwd else None,
        env=env, input=input_text, text=True, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, timeout=timeout, check=False)
    if completed.returncode:
        command = " ".join(str(x) for x in argv)
        raise RuntimeError(f"Command failed ({completed.returncode}): {command}\n"
            f"stdout:\n{completed.stdout[-4000:]}\nstderr:\n{completed.stderr[-4000:]}")
    return completed.stdout.strip()

def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()

def extract_beads_id(output):
    match = BEADS_ID.search(output)
    if not match:
        raise RuntimeError(f"Beads create output did not contain a task ID: {output[:1000]}")
    return match.group(0)

def parse_json_output(output):
    try:
        return json.loads(output)
    except json.JSONDecodeError:
        for index, character in enumerate(output):
            if character in "[{":
                try:
                    return json.loads(output[index:])
                except json.JSONDecodeError:
                    continue
    raise RuntimeError(f"Expected JSON output, received: {output[:1000]}")

def walk_dicts(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from walk_dicts(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk_dicts(child)

def find_project_name(payload, root):
    resolved_root = root.resolve()
    candidates = []
    for item in walk_dicts(payload):
        name = item.get("name") or item.get("project")
        path = item.get("root_path") or item.get("repo_path") or item.get("path") or item.get("root")
        if isinstance(name, str) and name:
            if isinstance(path, str) and path:
                try:
                    if Path(path).resolve() == resolved_root:
                        return name
                except OSError:
                    pass
            candidates.append(name)
    unique = list(dict.fromkeys(candidates))
    if len(unique) == 1:
        return unique[0]
    raise RuntimeError(f"Could not identify Codebase Memory project for {root}: {payload!r}")

def verify_beads(binary):
    version = run([binary, "--version"], timeout=30)
    if "1.3.4" not in version:
        raise RuntimeError(f"Expected Beads 1.3.4, got: {version}")
    with tempfile.TemporaryDirectory(prefix="mcp-lab-beads-") as temporary:
        root = Path(temporary)
        beads_dir, home = root / ".beads", root / "home"
        beads_dir.mkdir(); home.mkdir()
        env = os.environ.copy()
        env.update({"BEADS_DIR": str(beads_dir), "HOME": str(home)})
        run([binary, "init", "--quiet", "--stealth"], cwd=root, env=env, timeout=120)
        parent = extract_beads_id(run([binary, "create", "MCP Lab CI smoke parent", "-p", "0"], cwd=root, env=env))
        child = extract_beads_id(run([binary, "create", "MCP Lab CI smoke child", "-p", "1"], cwd=root, env=env))
        run([binary, "dep", "add", child, parent], cwd=root, env=env)
        ready_before = run([binary, "ready", "--json"], cwd=root, env=env)
        if parent not in ready_before or child in ready_before:
            raise RuntimeError("Beads did not enforce the parent/child blocker.")
        run([binary, "update", parent, "--claim"], cwd=root, env=env)
        run([binary, "close", parent], cwd=root, env=env)
        ready_after = run([binary, "ready", "--json"], env=env)
        if child not in ready_after:
            raise RuntimeError("Closing the Beads blocker did not make the child task ready.")
        run([binary, "update", child, "--claim"], cwd=root, env=env)
        run([binary, "close", child], cwd=root, env=env)
        doctor = run([binary, "doctor"], cwd=root, env=env, timeout=120)
    return {"version": version, "parent_task": parent, "child_task": child,
            "doctor": doctor[-500:], "result": "pass"}

def verify_openspec(binary, repo_root):
    version = run([binary, "--version"], timeout=30)
    if "2.3.0" not in version:
        raise RuntimeError(f"Expected OpenSpec 2.3.0, got: {version}")
    with tempfile.TemporaryDirectory(prefix="mcp-lab-openspec-") as temporary:
        root = Path(temporary)
        project, home, config_home = root / "init-fixture", root / "home", root / "config"
        project.mkdir(); home.mkdir(); config_home.mkdir()
        env = os.environ.copy()
        env.update({"HOME": str(home), "XDG_CONFIG_HOME": str(config_home)})
        run([binary, "init", str(project), "--tools", "none"], env=env, timeout=120)
        generated = project / "openspec" / "config.yaml"
        if not generated.is_file() or "schema: spec-driven" not in generated.read_text(encoding="utf-8"):
            raise RuntimeError("OpenSpec native init did not create spec-driven project config.")
    validation = run([binary, "validate", "--all", "--strict", "--no-interactive"],
                     cwd=repo_root, timeout=180)
    listing = run([binary, "list", "--json"], cwd=repo_root, timeout=60)
    if "greenfield-mcp-lab-platform" not in listing:
        raise RuntimeError("OpenSpec did not discover the active greenfield change.")
    return {"version": version, "validation": validation,
            "change": "greenfield-mcp-lab-platform", "result": "pass"}

def verify_codebase_memory(binary, repo_root):
    version = run([binary, "--version"], timeout=30)
    if "0.12.1" not in version:
        raise RuntimeError(f"Expected Codebase Memory 0.12.1, got: {version}")
    if not (repo_root / KNOWN_SOURCE).is_file():
        raise RuntimeError(f"Expected known source file does not exist: {KNOWN_SOURCE}")
    head = run(["git", "rev-parse", "HEAD"], cwd=repo_root)
    if run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=repo_root):
        raise RuntimeError("Codebase Memory CI requires a clean checkout.")
    with tempfile.TemporaryDirectory(prefix="mcp-lab-cbm-") as temporary:
        root = Path(temporary)
        worktree, cache, home = root / "mcp-lab", root / "cbm-cache", root / "home"
        home.mkdir()
        env = os.environ.copy()
        env.update({"HOME": str(home), "CBM_ALLOWED_ROOT": str(worktree),
            "CBM_CACHE_DIR": str(cache), "CBM_WORKERS": "2",
            "CBM_MEM_BUDGET_MB": "2048", "CBM_LOG_LEVEL": "error"})
        run(["git", "worktree", "add", "--detach", str(worktree), head], cwd=repo_root, timeout=120)
        try:
            if run(["git", "rev-parse", "HEAD"], cwd=worktree) != head:
                raise RuntimeError("Detached worktree is not at the selected commit.")
            if run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=worktree):
                raise RuntimeError("Detached worktree is not clean.")
            indexed = run([binary, "cli", "index_repository", "--repo-path", str(worktree)],
                          env=env, timeout=900)
            projects = parse_json_output(run([binary, "cli", "list_projects", "--format", "json"],
                                             env=env, timeout=120))
            project = find_project_name(projects, worktree)
            status = run([binary, "cli", "index_status", "--project", project, "--format", "json"],
                         env=env, timeout=120)
            coverage_args = json.dumps({"project": project, "scopes": ["."], "paths": [KNOWN_SOURCE]})
            coverage_args_file = root / "coverage-args.json"
            coverage_args_file.write_text(coverage_args, encoding="utf-8")
            coverage = run([binary, "cli", "--quiet", "check_index_coverage",
                            "--args-file", str(coverage_args_file), "--format", "json"],
                           env=env, timeout=120)
            query = run([binary, "cli", "search_graph", "--project", project,
                         "--name-pattern", ".*MCPConfig.*", "--format", "json"],
                        env=env, timeout=120)
            if KNOWN_SOURCE not in coverage:
                raise RuntimeError("Codebase Memory coverage response omitted the requested source path.")
            if KNOWN_SYMBOL not in query:
                raise RuntimeError("Codebase Memory did not return the known MCPConfig symbol.")
            if run(["git", "rev-parse", "HEAD"], cwd=worktree) != head:
                raise RuntimeError("Indexed worktree HEAD changed.")
            if run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=worktree):
                raise RuntimeError("Indexed worktree became dirty.")
            return {"repository": "Joka-kun/mcp-lab", "commit": head,
                "worktree_clean_before_after": True, "project": project,
                "codebase_memory_version": version, "index_result_sha256": digest(indexed),
                "index_status_sha256": digest(status), "coverage_sha256": digest(coverage),
                "known_symbol": KNOWN_SYMBOL, "symbol_query_sha256": digest(query), "result": "pass"}
        finally:
            run(["git", "worktree", "remove", "--force", str(worktree)], cwd=repo_root, timeout=120)

def verify_superpowers(root):
    actual = run(["git", "rev-parse", "HEAD"], cwd=root)
    if actual != SUPERPOWERS_COMMIT:
        raise RuntimeError(f"Superpowers commit mismatch: expected {SUPERPOWERS_COMMIT}, got {actual}")
    required = ["skills/using-superpowers/SKILL.md", "skills/brainstorming/SKILL.md",
        "skills/writing-plans/SKILL.md", "skills/test-driven-development/SKILL.md",
        "skills/systematic-debugging/SKILL.md", "skills/using-git-worktrees/SKILL.md",
        "skills/verification-before-completion/SKILL.md",
        ".agents/plugins/marketplace.json", ".claude-plugin/marketplace.json"]
    missing = [path for path in required if not (root / path).is_file()]
    if missing:
        raise RuntimeError(f"Superpowers pack missing upstream files: {missing}")
    for relative in (".agents/plugins/marketplace.json", ".claude-plugin/marketplace.json"):
        payload = json.loads((root / relative).read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or not isinstance(payload.get("plugins"), list) or not payload["plugins"]:
            raise RuntimeError(f"Invalid Superpowers marketplace manifest: {relative}")
    return {"version": "7.0.2", "commit": actual, "result": "pass"}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--bd", type=Path, required=True)
    parser.add_argument("--openspec", type=Path, required=True)
    parser.add_argument("--codebase-memory", type=Path, required=True)
    parser.add_argument("--superpowers-root", type=Path, required=True)
    args = parser.parse_args()
    try:
        results = {
            "beads": verify_beads(str(args.bd.resolve())),
            "openspec": verify_openspec(str(args.openspec.resolve()), args.repo_root.resolve()),
            "codebase_memory": verify_codebase_memory(str(args.codebase_memory.resolve()), args.repo_root.resolve()),
            "superpowers": verify_superpowers(args.superpowers_root.resolve()),
        }
        report = {"repository": "Joka-kun/mcp-lab", "results": results}
        rendered = json.dumps(report, indent=2, sort_keys=True)
        print(rendered)
        summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as summary:
                summary.write("## Developer Ecosystem native qualification\n\n")
                summary.write("All four pinned upstream components passed their CI contract checks.\n\n")
                summary.write(rendered + "\n")
        return 0
    except Exception as error:
        print(f"Developer Ecosystem verification failed: {error}", file=sys.stderr)
        return 1

if __name__ == "__main__":
    raise SystemExit(main())
