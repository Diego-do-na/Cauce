"""Measure one legacy coordination cycle, including CLI startup and local Git.

Count the Python entry points for claim, prompt preparation and finish.
Exclude shell wrappers, Git helpers, fixture setup and the agent's own work.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from time import perf_counter

import yaml

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parents[1] / "scripts"
TASK = {
    "id": "T001",
    "title": "Add a health check",
    "description": "Return 'ok' from health() in src/api.py.",
    "status": "todo",
    "scope": ["src/api.py"],
    "depends_on": [],
    "test_paths": [],
}


def measure(root: Path) -> dict:
    repo = root / "repo"
    repo.mkdir()
    # No inherited Git overrides, Cauce board settings or Discord credentials.
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(root),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": str(root / ".gitconfig"),
        "GIT_ALLOW_PROTOCOL": "file",
        "CAUCE_NO_DOTENV": "1",
        "PYTHONUTF8": "1",
    }

    def run(*args, cwd=repo):
        result = subprocess.run(args, cwd=cwd, env=env, capture_output=True,
                                text=True, encoding="utf-8", timeout=60)
        if result.returncode:
            raise RuntimeError(f"{args} failed\n{result.stdout}\n{result.stderr}")
        return result.stdout

    board = repo / "orchestration/tasks.yaml"
    board.parent.mkdir()
    board.write_text(yaml.safe_dump({"tasks": [TASK]}), encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src/api.py").write_text("def health():\n    pass\n")
    run("git", "init", "--bare", "-b", "main", root / "origin.git")
    run("git", "init", "-b", "main")
    run("git", "config", "--global", "user.name", "benchmark")
    run("git", "config", "--global", "user.email", "benchmark@example.invalid")
    run("git", "add", "src", board)
    run("git", "commit", "-m", "Seed example board")
    run("git", "remote", "add", "origin", root / "origin.git")
    run("git", "push", "-u", "origin", "main")

    timings = {}

    def invoke(script, *args):
        start = perf_counter()
        output = run(sys.executable, "-B", SCRIPTS / script, *args)
        timings[script] = round((perf_counter() - start) * 1000, 3)
        return output

    task_id = TASK["id"]
    invoke("claim_task.py", "--owner", "benchmark")
    # agent_cmd emits NUL-terminated argv with prompt.build_prompt() last.
    argv = invoke("agent_cmd.py", "--agent", "claude", "--task", task_id)
    prompt = argv.rstrip("\0").split("\0")[-1]
    if task_id not in prompt:
        raise RuntimeError("Missing task in agent prompt")

    worktree = root / f"task-{task_id}"
    solution = "def health():\n    return 'ok'\n"
    (worktree / "src/api.py").write_text(solution)
    run("git", "commit", "-am", "Implement health check", cwd=worktree)
    invoke("finish_task.py", "--task-id", task_id)
    if (yaml.safe_load(board.read_text())["tasks"][0]["status"] != "done"
            or (repo / "src/api.py").read_text() != solution):
        raise RuntimeError("Finish did not complete the task and merge the change")

    return {
        "task": TASK,
        "prompt_chars": len(prompt),
        "prompt_tokens_approx": len(prompt) / 4,
        "script_invocations": len(timings),
        "latency_ms": timings,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=HERE / "baseline.json")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        result = measure(Path(directory).resolve())
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
