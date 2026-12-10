"""
init_wizard.py: `cauce init`. Sets up THIS machine in about a minute.

Asks (or takes as flags, for scripting):
  1. your name (task owner, also `git config user.name` if empty)
  2. which agent CLIs this machine runs (detects what is installed; you
     can turn any of them off, e.g. you have copilot but no quota today)
  3. the helper agent for headless jobs (review, distill, plan, checkpoints)
  4. automatic review / distill / session resume switches
  5. optionally the target repo (CAUCE_TARGET_REPO) and whether the team
     shares its board through that repo (CAUCE_SHARED_BOARD)

Writes orchestration/local.yaml (gitignored) and updates only those two keys
in orchestration/.env (other lines, secrets included, are kept as they are).

    python orchestration/scripts/init_wizard.py
    python orchestration/scripts/init_wizard.py --yes --agents claude,agy --helper claude
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
from pathlib import Path

from local_config import AGENT_LABELS, LOCAL_FILE, SUPPORTED_AGENTS, load_local, save_local

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


def ask(question: str, default: str = "", assume_yes: bool = False) -> str:
    if assume_yes:
        return default
    hint = f" [{default}]" if default else ""
    try:
        answer = input(f"{question}{hint}: ").strip()
    except EOFError:
        answer = ""
    return answer or default


def ask_yes(question: str, default: bool, assume_yes: bool = False) -> bool:
    if assume_yes:
        return default
    d = "S/n" if default else "s/N"
    try:
        answer = input(f"{question} ({d}): ").strip().lower()
    except EOFError:
        answer = ""
    if not answer:
        return default
    return answer[0] in ("s", "y")


def set_env_key(key: str, value: str, path: Path = ENV_FILE) -> None:
    """Set KEY=value in .env, replacing an existing (or commented) line for
    that key, keeping every other line untouched."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    pattern = re.compile(rf"^\s*#?\s*(export\s+)?{re.escape(key)}=")
    new_line = f"{key}={value}"
    for i, line in enumerate(lines):
        if pattern.match(line) and not line.lstrip().startswith("#"):
            lines[i] = new_line
            break
    else:
        lines.append(new_line)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def git_name() -> str:
    r = subprocess.run(["git", "config", "user.name"], capture_output=True, text=True, check=False)
    return r.stdout.strip()


def main() -> None:
    parser = argparse.ArgumentParser(description="Set up Cauce on this machine.")
    parser.add_argument("--yes", action="store_true", help="accept defaults, no questions")
    parser.add_argument("--owner")
    parser.add_argument("--agents", help="comma list, e.g. claude,agy,copilot,cursor-agent")
    parser.add_argument("--helper", help="agent for headless jobs, or 'none'")
    parser.add_argument("--target", help="path of the repo Cauce works on (external mode)")
    parser.add_argument("--shared-board", choices=("yes", "no"))
    args = parser.parse_args()
    y = args.yes
    cfg = load_local()

    print("Cauce init: this machine's setup\n")

    owner = args.owner or ask("Your name (task owner)", cfg.get("owner") or git_name(), y)
    if owner and not git_name():
        subprocess.run(["git", "config", "--global", "user.name", owner], check=False)
    cfg["owner"] = owner

    print("\nAgent CLIs (only the ones you choose will be launched on this machine):")
    if args.agents:
        chosen = [a.strip() for a in args.agents.split(",") if a.strip()]
        chosen = ["cursor-agent" if a == "cursor" else a for a in chosen]
    else:
        previous = cfg.get("agents") or []
        chosen = []
        for agent in SUPPORTED_AGENTS:
            installed = shutil.which(agent) is not None
            status = "installed" if installed else "not installed"
            default = (agent in previous) if previous else (installed and agent != "muse")
            if not installed:
                print(f"  {AGENT_LABELS[agent]}: {status}, skipped")
                continue
            if ask_yes(f"  Use {AGENT_LABELS[agent]}? ({status})", default, y):
                chosen.append(agent)
    unknown = [a for a in chosen if a not in SUPPORTED_AGENTS]
    if unknown:
        raise SystemExit(f"unknown agents: {unknown}. Valid: {', '.join(SUPPORTED_AGENTS)}")
    missing = [a for a in chosen if not shutil.which(a)]
    if missing:
        print(f"  note: {', '.join(missing)} not on PATH yet; they are saved but skipped until installed")
    cfg["agents"] = chosen

    helper_default = cfg.get("helper") or ("claude" if "claude" in chosen else (chosen[0] if chosen else ""))
    helper = args.helper if args.helper is not None else ask(
        "\nHelper agent for headless jobs (review, handoff cards, plan, checkpoints), or 'none'", helper_default or "none", y)
    cfg["helper"] = "" if helper in ("none", "") else helper

    has_helper = bool(cfg["helper"])
    cfg["review"] = ask_yes("Review each session's diff automatically before finishing?", has_helper, y) if has_helper else False
    cfg["distill"] = ask_yes("Turn handoffs into short interface cards (cheap model call per task)?", has_helper, y) if has_helper else False
    cfg["resume"] = ask_yes("Reopen an agent's previous session when relaunching a task?", True, y)

    save_local(cfg)
    print(f"\nSaved {LOCAL_FILE}")

    target = args.target if args.target is not None else ask(
        "\nRepo to work on (external mode; empty = Cauce manages the repo it lives in)", "", y)
    if target:
        path = Path(target).expanduser()
        if not (path / ".git").exists():
            print(f"  warning: {path} is not a git repo (yet); saved anyway")
        set_env_key("CAUCE_TARGET_REPO", str(path))
        shared = (args.shared_board == "yes") if args.shared_board else ask_yes(
            "Share the board with your team through that repo (branch cauce/board)?", True, y)
        set_env_key("CAUCE_SHARED_BOARD", "1" if shared else "0")
        print(f"  CAUCE_TARGET_REPO and CAUCE_SHARED_BOARD saved in {ENV_FILE}")

    print("\nDone. Next:  cauce doctor   then   cauce fleet   (and cauce dash)")


if __name__ == "__main__":
    main()
