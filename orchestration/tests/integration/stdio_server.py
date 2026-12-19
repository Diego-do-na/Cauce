"""Run FastMCP or its tool registry against disposable state."""
import json
from pathlib import Path
import subprocess
import sys

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core import events
from core.mcp import backend, registry, server
from core.memory import MemoryStore
from core.store import Store


def serve(state: Path, *, registry_only=False):
    root = state / "main"
    board = state / "board.yaml"
    events.EVENTS_DIR = state / "events"

    # Substitute only the script boundary. No remotes, real local worktree
    # and merge. Fail closed if a tool asks to run an unexpected command.
    def run(name, args):
        data = yaml.safe_load(board.read_text())
        task, = data["tasks"]
        if (name, args) == ("claim_task", ["--owner", "tester"]):
            assert task["status"] == "todo"
            task.update(status="claimed", owner="tester", branch="task/T1",
                        claimed_at="2026-12-18T00:00:00+00:00")
        elif name == "memory" and len(args) == 2 and args[0] == "remember":
            MemoryStore(store, root).remember(args[1])
            return subprocess.CompletedProcess(args, 0, "", "")
        elif (name, args) == ("finish_task", ["--task-id", "T1"]):
            assert task["status"] == "claimed"
            subprocess.run(["git", "merge", "--ff-only", task["branch"]],
                           cwd=root, check=True, capture_output=True)
            task["status"] = "done"
        else:
            raise AssertionError((name, args))
        board.write_text(yaml.safe_dump(data))
        return subprocess.CompletedProcess(args, 0, "", "")

    with Store.open(state / "state.db", tasks_file=board) as store:
        backend.use(backend.Backend(store=store, root=root, runner=run))
        if registry_only:
            for line in sys.stdin:
                name, kwargs = json.loads(line)
                print(json.dumps(registry.get(name).fn(**kwargs)), flush=True)
        else:
            raise SystemExit(server.main([]))


if __name__ == "__main__":
    serve(Path(sys.argv[1]), registry_only="--registry" in sys.argv[2:])
