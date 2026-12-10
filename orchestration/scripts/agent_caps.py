"""
agent_caps.py: what each installed agent CLI can actually do, read from its
own `--help` instead of assumed. CLIs change flags between versions; a wrong
flag would break a launch in the middle of a hackathon, so Cauce only passes
a flag after seeing it in that CLI's help text.

Capabilities:
  resume    flag that reopens the most recent session in the current folder
            (claude --continue, copilot --continue, ...). Used when a task is
            reopened or resumed, so the agent keeps its own memory.
  headless  how to run one prompt non interactively and print the answer
            (claude -p, copilot -p, cursor-agent -p, ...). Used by the
            review, handoff cards, plan and AI checkpoints.

agents.yaml may force either one per agent (`resume_flag`, `headless_flag`;
"" disables it). Results are cached per binary (path + mtime) in
~/.cache/cauce/caps.json.

    python orchestration/scripts/agent_caps.py resume claude    # prints the flag or nothing
    python orchestration/scripts/agent_caps.py show
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from router import load_profiles

CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "cauce" / "caps.json"

# Candidates in order of preference. "continue" style flags reopen the latest
# session of the folder with no picker, which is what a relaunch wants.
RESUME_CANDIDATES = {
    "claude": ["--continue"],
    "copilot": ["--continue"],
    "cursor-agent": ["--continue", "--resume"],
    "agy": ["--continue", "--resume"],
    "muse": ["--continue"],
}
HEADLESS_CANDIDATES = ["-p", "--print"]


def _help_text(agent: str) -> str:
    path = shutil.which(agent)
    if not path:
        return ""
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = 0
    key = f"{path}:{mtime}"
    cache: dict[str, str] = {}
    try:
        cache = json.loads(CACHE.read_text())
    except (OSError, ValueError):
        cache = {}
    if key in cache:
        return cache[key]
    text = ""
    for args in (["--help"], ["help"]):
        try:
            r = subprocess.run([agent, *args], capture_output=True, text=True, timeout=20,
                               stdin=subprocess.DEVNULL)
            text = (r.stdout or "") + (r.stderr or "")
        except (OSError, subprocess.TimeoutExpired):
            text = ""
        if "--" in text:
            break
    cache[key] = text
    try:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps(cache))
    except OSError:
        pass
    return text


def _has_flag(help_text: str, flag: str) -> bool:
    return re.search(r"(?<![\w-])" + re.escape(flag) + r"(?![\w-])", help_text) is not None


def _override(agent: str, key: str) -> str | None:
    prof = (load_profiles().get("agents") or {}).get(agent) or {}
    if key in prof:
        return str(prof.get(key) or "")
    return None


def resume_flag(agent: str) -> str:
    forced = _override(agent, "resume_flag")
    if forced is not None:
        return forced
    text = _help_text(agent)
    for flag in RESUME_CANDIDATES.get(agent, ["--continue"]):
        if _has_flag(text, flag):
            return flag
    return ""


def headless_flag(agent: str) -> str:
    forced = _override(agent, "headless_flag")
    if forced is not None:
        return forced
    text = _help_text(agent)
    for flag in HEADLESS_CANDIDATES:
        if _has_flag(text, flag):
            return flag
    return ""


def main() -> None:
    if len(sys.argv) >= 3 and sys.argv[1] in ("resume", "headless"):
        fn = resume_flag if sys.argv[1] == "resume" else headless_flag
        print(fn(sys.argv[2]))
        return
    for agent in ("claude", "agy", "copilot", "cursor-agent", "muse"):
        if shutil.which(agent):
            print(f"{agent:13s} resume={resume_flag(agent) or '-':12s} headless={headless_flag(agent) or '-'}")
        else:
            print(f"{agent:13s} not installed")


if __name__ == "__main__":
    main()
