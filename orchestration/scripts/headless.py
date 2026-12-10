"""
headless.py: run one prompt through the helper agent, non interactively,
and get its answer back as text. Powers the review, the handoff cards, the
AI part of checkpoints and the planner.

The helper is local.yaml's `helper` (set by `cauce init`); its headless flag
(-p / --print) is read from the CLI's own help (agent_caps.py). It runs on
the agent's LIGHT tier model from agents.yaml (haiku for claude) because
these jobs are summaries, not engineering. Runs in an empty temp folder and
gets everything it needs inside the prompt, so it never touches the repo.

Every caller treats None as "no helper available" and carries on without it.
"""

from __future__ import annotations

import os
import subprocess
import tempfile

from agent_caps import headless_flag
from local_config import helper_agent
from router import load_profiles

DEFAULT_TIMEOUT_S = 240
MAX_PROMPT_CHARS = 60_000


def run_headless(prompt: str, agent: str | None = None, timeout: float | None = None,
                 tier: str = "light") -> str | None:
    agent = agent or helper_agent()
    if not agent:
        return None
    flag = headless_flag(agent)
    if not flag:
        return None
    if os.environ.get("CAUCE_NO_HEADLESS") == "1":
        return None
    argv = [agent]
    model = str(((load_profiles().get("agents") or {}).get(agent) or {}).get("models", {}).get(tier) or "")
    if model:
        argv += ["--model", model]
    argv += [flag, prompt[:MAX_PROMPT_CHARS]]
    timeout = timeout or float(os.environ.get("CAUCE_HEADLESS_TIMEOUT_S", DEFAULT_TIMEOUT_S))
    with tempfile.TemporaryDirectory(prefix="cauce-headless-") as tmp:
        try:
            r = subprocess.run(argv, cwd=tmp, capture_output=True, text=True, timeout=timeout,
                               stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            return None
    out = (r.stdout or "").strip()
    if r.returncode != 0 or not out:
        return None
    return out
