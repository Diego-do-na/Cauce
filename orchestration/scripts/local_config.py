"""
local_config.py: what THIS machine has and wants, in orchestration/local.yaml.

Not everyone on the team has every agent CLI. local.yaml (gitignored, one per
machine, written by `cauce init`) says which agents this machine may launch,
plus a few personal switches:

    owner: Diego
    agents: [claude, agy, copilot]     # the agents this machine runs
    helper: claude                     # agent for headless jobs (review, distill, plan, checkpoints); "" = none
    review: true                       # automatic review of each session's diff before [f]inish
    distill: true                      # turn handoffs into short interface cards (uses helper)
    resume: true                       # reopen an agent's previous session when its CLI supports it

Without local.yaml everything falls back to sensible defaults: the agents
found on PATH, review/distill off, resume on.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

import yaml

# CAUCE_LOCAL_FILE points somewhere else (tests, or several profiles on one machine).
LOCAL_FILE = Path(os.environ.get("CAUCE_LOCAL_FILE") or Path(__file__).resolve().parents[1] / "local.yaml")

# Every agent CLI Cauce knows how to drive, in the order the wizard asks.
SUPPORTED_AGENTS = ("claude", "codex", "agy", "opencode", "copilot", "cursor-agent", "muse")
AGENT_LABELS = {
    "claude": "Claude Code (claude)",
    "codex": "OpenAI Codex CLI (codex)",
    "opencode": "opencode con modelo local (opencode)",
    "agy": "Google Antigravity (agy)",
    "copilot": "GitHub Copilot CLI (copilot)",
    "cursor-agent": "Cursor CLI (cursor-agent)",
    "muse": "Meta Muse Code (muse)",
}

DEFAULTS: dict[str, Any] = {
    "owner": "",
    "agents": None,  # None = autodetect from PATH
    "helper": "",
    "review": False,
    "distill": False,
    "resume": True,
}


def load_local(path: Path | None = None) -> dict[str, Any]:
    p = path or LOCAL_FILE
    cfg = dict(DEFAULTS)
    cfg["_from_file"] = False
    try:
        with open(p, "r", encoding="utf-8") as f:
            cfg.update(yaml.safe_load(f) or {})
            cfg["_from_file"] = True
    except (OSError, yaml.YAMLError):
        pass
    return cfg


def save_local(cfg: dict[str, Any], path: Path | None = None) -> None:
    p = path or LOCAL_FILE
    header = (
        "# local.yaml: this machine's Cauce settings (gitignored, written by `cauce init`).\n"
        "# agents: the agent CLIs this machine runs. helper: agent used for headless jobs.\n"
    )
    body = {k: cfg.get(k, DEFAULTS.get(k)) for k in ("owner", "agents", "helper", "review", "distill", "resume")}
    with open(p, "w", encoding="utf-8") as f:
        f.write(header)
        yaml.safe_dump(body, f, sort_keys=False, default_flow_style=None, allow_unicode=True)


def installed_agents() -> list[str]:
    return [a for a in SUPPORTED_AGENTS if shutil.which(a)]


def enabled_agents(cfg: dict[str, Any] | None = None) -> list[str]:
    """Agents this machine should use: the ones listed in local.yaml that are
    actually installed, or every installed one when local.yaml lists none."""
    cfg = cfg or load_local()
    listed = cfg.get("agents")
    installed = installed_agents()
    if not listed:
        return installed
    norm = ["cursor-agent" if a == "cursor" else a for a in listed]
    return [a for a in norm if a in installed]


def helper_agent(cfg: dict[str, Any] | None = None) -> str:
    """Agent for headless jobs. With local.yaml: its `helper` if installed,
    else none. Without local.yaml: claude if installed. '' means headless
    features (review, distill, plan, AI checkpoints) quietly skip."""
    cfg = cfg or load_local()
    if cfg.get("_from_file"):
        wanted = str(cfg.get("helper") or "").strip()
        return wanted if wanted and shutil.which(wanted) else ""
    return "claude" if shutil.which("claude") else ""


def _cli() -> None:  # pragma: no cover
    import sys
    cfg = load_local()
    if len(sys.argv) > 1 and sys.argv[1] == "agents":
        print(" ".join(enabled_agents(cfg)))
    elif len(sys.argv) > 1 and sys.argv[1] == "helper":
        print(helper_agent(cfg))
    elif len(sys.argv) > 2 and sys.argv[1] == "get":
        val = cfg.get(sys.argv[2])
        print("" if val is None else (" ".join(val) if isinstance(val, list) else val))
    else:
        print(yaml.safe_dump({k: v for k, v in cfg.items() if not k.startswith("_")}, sort_keys=False))


if __name__ == "__main__":
    _cli()
