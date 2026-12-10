"""
agent_cmd.py: the exact command line to launch an agent CLI on a task.

One place for what used to be copy pasted (and had already drifted) between
work.sh and autopilot.sh: model and effort per agent (via router.py's
launch_settings: env pin > agents.yaml tier table > CLI default), the
agent specific flags, and the initial prompt (prompt.py, with handoffs and
parallel work context).

Prints the argv NUL separated on stdout so the shell can read it into an
array safely (bash 3.2 on macOS included), and a one line summary on stderr:

    while IFS= read -r -d '' a; do ARGS+=("$a"); done < <(python scripts/agent_cmd.py --agent claude --task T014)

Never prints secrets: per agent env (META_API_KEY for muse) is still
handled by _env.sh's prepare_agent_env.
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

from common import CauceError, find_task, load_tasks, read_dotenv, sync_board, task_worktree_path
from prompt import HANDOFF_FILE, _retry_section, build_prompt
from router import launch_settings, load_profiles

# CLIs that take the initial prompt via -i instead of as a trailing argument.
PROMPT_VIA_I = {"copilot", "agy"}
# Flag each CLI uses for reasoning effort (absent = it has none).
EFFORT_FLAG = {"muse": "--reasoning-effort", "copilot": "--reasoning-effort", "agy": "--effort"}


def continuation_prompt(task: dict[str, Any]) -> str:
    """What a RESUMED session gets: the agent already has the task, the rules
    and its own work in context, so only the delta is sent (failure output,
    a nudge) instead of the full prompt again. Saves the context window."""
    parts = [f"Continue working on {task['id']}: {task.get('title', '')}. You are resuming your previous session "
             f"in this worktree; check `git status` and `git log` for where you left off."]
    retry = _retry_section(task, include_checkpoint=False)
    if retry:
        parts.append(retry)
    parts.append(f"When done, commit and update `{HANDOFF_FILE}` (with its ## Lessons section).")
    return "\n\n".join(parts)


def build_argv(agent: str, task: dict[str, Any], data: dict[str, Any],
               dotenv: dict[str, str] | None = None, resume: bool = False,
               root: Any = None) -> tuple[list[str], dict[str, str]]:
    dotenv = dotenv if dotenv is not None else {}
    settings = launch_settings(agent, task, load_profiles(), dotenv)
    argv = [agent]
    resume_flag = ""
    if resume and not (task.get("checkpoint") or {}).get("text"):
        from agent_caps import resume_flag as detect  # noqa: PLC0415
        resume_flag = detect(agent)
    if resume_flag:
        argv.append(resume_flag)
    settings["resume"] = resume_flag
    if settings["model"]:
        argv += ["--model", settings["model"]]
    flag = EFFORT_FLAG.get(agent)
    if flag and settings["effort"]:
        argv += [flag, settings["effort"]]
    if agent == "agy":
        import os
        mode = os.environ.get("CAUCE_AGY_MODE") or dotenv.get("CAUCE_AGY_MODE") or "auto"
        argv += ["--mode", mode]
        if (os.environ.get("CAUCE_AGY_SKIP_PERMISSIONS") or dotenv.get("CAUCE_AGY_SKIP_PERMISSIONS")) == "1":
            argv.append("--dangerously-skip-permissions")
    prompt = continuation_prompt(task) if resume_flag else build_prompt(task, data, root=root)
    if prompt:
        argv += (["-i", prompt] if agent in PROMPT_VIA_I else [prompt])
    return argv, settings


def main() -> None:
    parser = argparse.ArgumentParser(description="Print the launch command for an agent on a task.")
    parser.add_argument("--agent", required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--print", action="store_true", help="human readable instead of NUL separated")
    parser.add_argument("--resume", action="store_true",
                        help="reopen the agent's previous session if its CLI supports it (and local.yaml allows)")
    args = parser.parse_args()
    agent = "cursor-agent" if args.agent == "cursor" else args.agent
    try:
        try:
            sync_board()  # fresh view of what the other agents hold (team board / internal mode)
        except CauceError:
            pass
        data = load_tasks()
        task = find_task(data, args.task)
        if task is None:
            raise CauceError(f"no task {args.task!r} on the board")
        from local_config import load_local  # noqa: PLC0415
        resume = args.resume and bool(load_local().get("resume", True))
        root = task_worktree_path(task["id"])
        argv, s = build_argv(agent, task, data, read_dotenv(), resume=resume,
                             root=root if root.is_dir() else None)
    except CauceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
    print(f"{args.task}: {s['tier']} tier -> model {s['model'] or 'agent default'}"
          f"{', effort ' + s['effort'] if s['effort'] else ''} ({s['source']})"
          f"{', resuming previous session (' + s['resume'] + ')' if s.get('resume') else ', fresh session'}"
          f", prompt {len(argv[-1]) if len(argv) > 1 else 0} chars", file=sys.stderr)
    if args.print:
        print(" ".join(argv[:-1] + ["<prompt>"]))
        print("\n" + argv[-1])
        return
    sys.stdout.write("".join(a + "\0" for a in argv))


if __name__ == "__main__":
    main()
