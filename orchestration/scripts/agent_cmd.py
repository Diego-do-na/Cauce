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


# ---------------------------------------------------------------------------
# headless (auto mode): one non interactive run per task, no prompts.
# Permissions stay limited to the task's worktree; nothing here bypasses a
# CLI's safety switches. auto_loop.py is the only caller.
# ---------------------------------------------------------------------------

# Claude Code: tools it may use without asking. Anything else is refused (not
# asked) under -p, so a session never hangs waiting for a human.
CLAUDE_ALLOWED = [
    "Read", "Edit", "Write", "Glob", "Grep", "TodoWrite",
    "Bash(git status:*)", "Bash(git diff:*)", "Bash(git log:*)", "Bash(git add:*)",
    "Bash(git commit:*)", "Bash(git show:*)", "Bash(git restore:*)", "Bash(git mv:*)",
    "Bash(python:*)", "Bash(python3:*)", "Bash(pytest:*)", "Bash(pip install:*)",
    "Bash(ls:*)", "Bash(cat:*)", "Bash(head:*)", "Bash(tail:*)", "Bash(wc:*)",
    "Bash(grep:*)", "Bash(rg:*)", "Bash(find:*)", "Bash(mkdir:*)", "Bash(mv:*)",
    "Bash(cp:*)", "Bash(touch:*)", "Bash(sed:*)", "Bash(node:*)", "Bash(npm:*)", "Bash(npx:*)",
]
CLAUDE_DENIED = ["Bash(git push:*)", "Bash(git reset --hard:*)", "Bash(rm -rf:*)", "Bash(sudo:*)", "WebFetch"]

# opencode (v2 permission rules, last match wins): edit and run commands in
# the worktree, never outside it, never push, never read secrets.
OPENCODE_PERMISSIONS = [
    {"action": "read", "resource": "*", "effect": "allow"},
    {"action": "edit", "resource": "*", "effect": "allow"},
    {"action": "glob", "resource": "*", "effect": "allow"},
    {"action": "grep", "resource": "*", "effect": "allow"},
    {"action": "shell", "resource": "*", "effect": "allow"},
    {"action": "question", "resource": "*", "effect": "deny"},
    {"action": "webfetch", "resource": "*", "effect": "deny"},
    {"action": "websearch", "resource": "*", "effect": "deny"},
    {"action": "external_directory", "resource": "*", "effect": "deny"},
    {"action": "shell", "resource": "git push*", "effect": "deny"},
    {"action": "shell", "resource": "sudo *", "effect": "deny"},
    {"action": "shell", "resource": "rm -rf*", "effect": "deny"},
    {"action": "read", "resource": "*.env", "effect": "deny"},
]


def _opencode_config(dotenv: dict[str, str]) -> str:
    """OPENCODE_CONFIG_CONTENT for one run: the user's own inline config
    (CAUCE_OPENCODE_CONFIG, e.g. what Magnitude prints) plus the permission
    rules above. CAUCE_OPENCODE_PERMS=none sends no rules (older opencode)."""
    import json
    import os
    raw = os.environ.get("CAUCE_OPENCODE_CONFIG") or dotenv.get("CAUCE_OPENCODE_CONFIG") or ""
    try:
        cfg = json.loads(raw) if raw.strip() else {}
    except ValueError:
        cfg = {}
    if not isinstance(cfg, dict):
        cfg = {}
    perms = (os.environ.get("CAUCE_OPENCODE_PERMS") or dotenv.get("CAUCE_OPENCODE_PERMS") or "v2").strip()
    if perms == "v2":
        cfg["permissions"] = list(cfg.get("permissions") or []) + OPENCODE_PERMISSIONS
    elif perms == "v1":
        cfg["permission"] = {"edit": "allow", "bash": "allow", "webfetch": "deny", "external_directory": "deny"}
    return json.dumps(cfg)


def _codex_auto_flags() -> list[str]:
    """Sandbox limited to the worktree and no approval prompts, spelled the way
    THIS codex version accepts it (--full-auto was removed in newer releases)."""
    import shutil
    import subprocess
    text = ""
    if shutil.which("codex"):
        try:
            r = subprocess.run(["codex", "exec", "--help"], capture_output=True, text=True, timeout=20,
                               stdin=subprocess.DEVNULL)
            text = (r.stdout or "") + (r.stderr or "")
        except (OSError, subprocess.TimeoutExpired):
            text = ""
    if "--full-auto" in text:
        return ["--full-auto"]
    flags: list[str] = []
    if "--sandbox" in text:
        flags += ["--sandbox", "workspace-write"]
    else:
        flags += ["-c", 'sandbox_mode="workspace-write"']
    if "--ask-for-approval" in text:
        flags += ["--ask-for-approval", "never"]
    else:
        flags += ["-c", 'approval_policy="never"']
    return flags


def _agy_settings(dotenv: dict[str, str], root: Any) -> str:
    """Session-only settings.json for agy headless: it cannot prompt, so it needs
    allow-rules. File tools are limited to the worktree; shell to a short list.
    Override the whole JSON with CAUCE_AGY_SETTINGS (env or .env)."""
    import json, os  # noqa: PLC0415,E401
    custom = os.environ.get("CAUCE_AGY_SETTINGS") or dotenv.get("CAUCE_AGY_SETTINGS")
    if custom:
        return custom
    wt = str(root) if root else "."
    files = ("read_file", "write_file", "edit_file", "view_file", "list_dir", "grep_search", "find_by_name")
    allow = [f"{t}({wt}/**)" for t in files] + [f"{t}({wt})" for t in files]
    shell = ("git add", "git commit", "git status", "git diff", "git log", "python", "python3",
             "pytest", "node", "npm", "ls", "cat", "grep", "mkdir", "mv", "cp", "sed")
    allow += [f"run_command({c}*)" for c in shell]
    deny = [f"run_command({c}*)" for c in ("git push", "rm", "sudo", "curl", "wget")]
    deny += ["read_file(**/.env)", "read_file(**/.env.*)"]
    return json.dumps({"permissions": {"allow": allow, "deny": deny}})


def build_headless_argv(agent: str, task: dict[str, Any], data: dict[str, Any],
                        dotenv: dict[str, str] | None = None,
                        root: Any = None) -> tuple[list[str], dict[str, str], dict[str, str]]:
    """(argv, extra_env, settings) to run `agent` once on `task` without a TTY."""
    import os
    dotenv = dotenv if dotenv is not None else {}
    settings = launch_settings(agent, task, load_profiles(), dotenv)
    prompt = build_prompt(task, data, root=root)
    model, effort = settings["model"], settings["effort"]
    env: dict[str, str] = {}
    if agent == "claude":
        argv = ["claude", "-p", prompt, "--permission-mode", "acceptEdits",
                "--allowedTools", *CLAUDE_ALLOWED, "--disallowedTools", *CLAUDE_DENIED]
        if model:
            argv += ["--model", model]
    elif agent == "codex":
        argv = ["codex", "exec", *_codex_auto_flags()]
        if model:
            argv += ["-m", model]
        if effort:
            argv += ["-c", f"model_reasoning_effort={effort}"]
        argv.append(prompt)
    elif agent == "opencode":
        argv = ["opencode", "run"]
        if model:
            argv += ["-m", model]
        argv.append(prompt)
        env["OPENCODE_CONFIG_CONTENT"] = _opencode_config(dotenv)
    elif agent == "agy":
        from agent_caps import headless_flag  # noqa: PLC0415
        mode = os.environ.get("CAUCE_AGY_MODE") or dotenv.get("CAUCE_AGY_MODE") or "auto"
        argv = ["agy"]
        if model:
            argv += ["--model", model]
        # agy rejects --effort for the current models ("not supported for model"),
        # so it is opt-in: CAUCE_AGY_EFFORT=1 sends it.
        if effort and (os.environ.get("CAUCE_AGY_EFFORT") or dotenv.get("CAUCE_AGY_EFFORT")):
            argv += ["--effort", effort]
        argv += ["--mode", mode]
        argv += ["--settings", _agy_settings(dotenv, root)]
        flag = headless_flag("agy")
        argv += [flag, prompt] if flag else ["-i", prompt]
        settings["headless"] = flag or ""
    elif agent == "copilot":
        # Copilot CLI: allow only what a task needs inside the worktree; no push, no rm -rf.
        argv = ["copilot", "-p", prompt, "--allow-tool", "write"]
        for cmd in ("git add", "git commit", "git status", "git diff", "git log", "python", "python3",
                    "pytest", "node", "npm", "ls", "cat", "grep", "mkdir", "mv", "cp", "sed"):
            argv += ["--allow-tool", f"shell({cmd})"]
        for cmd in ("git push", "rm", "sudo", "curl", "wget"):
            argv += ["--deny-tool", f"shell({cmd})"]
        if model:
            argv += ["--model", model]
    else:
        from agent_caps import headless_flag  # noqa: PLC0415
        flag = headless_flag(agent) or "-p"
        argv = [agent, flag, prompt] + (["--model", model] if model else [])
    return argv, env, settings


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
