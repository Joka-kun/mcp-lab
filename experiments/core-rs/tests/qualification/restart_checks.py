"""Process-level crash/retry and concurrent writer checks on disposable roots."""
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from parity_harness import MODES, call, env_for, prereq_injections, seed, valid_args


def exercise(tool, point):
    with tempfile.TemporaryDirectory(prefix="restart-") as directory:
        root = Path(directory)
        args = valid_args(seed(root))
        flags = MODES["writable"]
        env = env_for(root, root / "gw", root / "up")
        if tool == "project_git_merge_apply":
            prereq_injections(flags, env, args)

        def invoke(name, params, crash=None):
            rows, proc = call([{"jsonrpc": "2.0", "id": 11, "method": "tools/call",
                                "params": {"name": name, "arguments": params}}],
                              flags, env, extra_env={"MCP_LAB_FAULT_INJECT": crash} if crash else None)
            if crash:
                assert proc.returncode == 86, (point, proc.returncode, proc.stderr[-400:], rows.get(11))
                return None
            result = rows[11]["result"]
            assert not result.get("isError"), (point, result)
            return result["structuredContent"]

        invoke(tool, args[tool], point)
        if tool == "dev_task_create":
            assert "parity-task" not in str(invoke("dev_tasks", args["dev_tasks"]))
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(invoke, tool, dict(args[tool], title=f"parallel-{i}",
                                                          idempotency_key=f"parallelkey{i}"))
                           for i in range(2)]
                for future in futures:
                    future.result()
            tasks = str(invoke("dev_tasks", args["dev_tasks"]))
            assert all(f"parallel-{i}" in tasks for i in range(2)), tasks
        result = invoke(tool, args[tool])
        print(point, result.get("status", "ok"), flush=True)


if __name__ == "__main__":
    for case in [("project_git_merge_apply", "merge-after-ref"),
                 ("project_move", "move-after-rename"), ("project_move", "move-after-commit"),
                 ("project_import", "import-after-rename"), ("dev_task_create", "task-before-rename")]:
        exercise(*case)
