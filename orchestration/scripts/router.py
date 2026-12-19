"""
router.py: Cauce's task router. Decides WHICH task an agent takes next and
WHICH model / effort it is launched with.

Pure module on purpose: no git, no file writes, no import of common.py.
It only takes board dicts and agent profiles, so it is fully unit tested
(tests/test_router.py) and both the CLI scripts and the dashboard can call
it without side effects.

How a pick works (router mode, the default):
  1. Candidates = todo tasks whose depends_on are all done, that this
     agent may take (`agents` list) and whose scope does not overlap a
     claimed task. Same hard rules as before; nothing that was refused is
     now allowed.
  2. Each candidate gets a score, every term explained in `reasons`:
       unlocks   how many todo tasks (transitively) wait on it: the
                 critical path goes first, so parallel agents never starve.
       strength  the task's kind is one of the agent's strengths.
       cost_fit  cheap agents lean to light tasks, expensive to heavy.
       pinned    the task explicitly names this agent in `agents`.
       history   this agent finished this kind faster than average before.
       order     tiny tiebreaker, earlier in the file wins.
  3. Highest score wins.

CAUCE_ROUTER=fifo restores the old behavior exactly (first eligible task
in file order), as an escape hatch if anything ever looks off mid demo.

CLI (handy on the day):
    python orchestration/scripts/router.py preview          # what each agent would pick now
    python orchestration/scripts/router.py explain T014     # tier, kind, model per agent
"""

from __future__ import annotations

import math
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

TIERS = ("light", "standard", "heavy")
TIER_LEVEL = {name: i + 1 for i, name in enumerate(TIERS)}
KINDS = ("frontend", "backend", "tests", "docs", "infra", "data", "refactor", "debug")

# Longest names first, so "cursor-agent" wins over "cursor".
KNOWN_AGENTS = ("cursor-agent", "copilot", "claude", "cursor", "muse", "agy", "codex", "opencode")

MODEL_TO_TIER = {
    "haiku": "light",
    "mini": "light",
    "sonnet": "standard",
    "opus": "heavy",
    "fable": "heavy",
    "argon": "heavy",
}

DEFAULT_WEIGHTS = {
    "unlocks": 3.0,
    "strength": 2.5,
    "cost_fit": 1.0,
    "pinned": 2.0,
    "history": 1.5,
    "order": 0.02,
}

DEFAULT_PROFILE = {"cost": 3, "strengths": [], "models": {}, "effort": {}}

PROFILES_FILE = Path(__file__).resolve().parents[1] / "agents.yaml"


# ---------------------------------------------------------------------------
# profiles
# ---------------------------------------------------------------------------

def load_profiles(path: Path | None = None) -> dict[str, Any]:
    """agents.yaml as {"agents": {...}, "weights": {...}}. A missing or broken
    file never breaks claiming: it just means default profiles."""
    p = path or PROFILES_FILE
    raw: dict[str, Any] = {}
    try:
        with open(p, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
    except (OSError, yaml.YAMLError):
        raw = {}
    agents = raw.get("agents") or {}
    weights = dict(DEFAULT_WEIGHTS)
    weights.update(((raw.get("router") or {}).get("weights") or {}))
    return {"agents": agents, "weights": weights}


def profile_for(agent: str | None, profiles: dict[str, Any]) -> dict[str, Any]:
    prof = dict(DEFAULT_PROFILE)
    if agent:
        prof.update((profiles.get("agents") or {}).get(agent) or {})
    return prof


def agent_of(owner: str | None) -> str | None:
    """The agent a loop runs, from its owner name (`<owner>-<agent>`, as
    fleet.sh and autopilot.sh name them). None for a plain human owner."""
    if not owner:
        return None
    for name in KNOWN_AGENTS:
        if owner == name or owner.endswith("-" + name):
            return "cursor-agent" if name == "cursor" else name
    # cursor-agent loops historically show up as "<owner>-agent".
    if owner.endswith("-agent"):
        return "cursor-agent"
    return None


def agent_allowed(task: dict[str, Any], owner: str) -> bool:
    """A task may list the agents allowed to take it (`agents`). Empty = anyone.
    "human" in the list means a plain human owner (no agent suffix) may take it."""
    allowed = task.get("agents") or []
    if not allowed:
        return True
    return (agent_of(owner) or "human") in allowed


# ---------------------------------------------------------------------------
# task classification
# ---------------------------------------------------------------------------

def base_tier(task: dict[str, Any]) -> str:
    """Tier before escalation: explicit `tier`, else suggested_model, else a
    guess from how big the task is."""
    explicit = str(task.get("tier") or "").strip().lower()
    if explicit in TIER_LEVEL:
        return explicit
    model = str(task.get("suggested_model") or "").lower()
    for key, tier in MODEL_TO_TIER.items():
        if key in model:
            return tier
    text = f"{task.get('title', '')} {task.get('description', '')}".lower()
    heavy_words = ("architecture", "design", "concurren", "race", "security", "migrat",
                   "refactor", "algorithm", "orchestr", "integrat", "debug", "performance")
    light_words = ("typo", "rename", "readme", "docs", "comment", "bump", "config", "copy")
    words = len(text.split())
    scope = len(task.get("scope") or [])
    if any(w in text for w in heavy_words) or words > 220 or scope >= 6:
        return "heavy"
    if (any(w in text for w in light_words) and words < 90) or (words < 40 and scope <= 1):
        return "light"
    return "standard"


def effective_tier(task: dict[str, Any]) -> str:
    """base_tier bumped one step per failed attempt, capped at heavy."""
    attempts = int(task.get("attempts") or 0)
    level = min(TIER_LEVEL[base_tier(task)] + max(attempts, 0), len(TIERS))
    return TIERS[level - 1]


_TEST_PATH_HINTS = ("tests/", "test/", "test_", "_test.", ".spec.", ".test.", "conftest", "fixtures/")
_DOC_PATH_HINTS = (".md", "docs/", ".rst", ".txt")

# kind -> (path hints, word hints). Tests and docs are decided separately
# (see task_kind): nearly every task carries a test file and a "read the
# spec" line, so they would otherwise swallow everything.
_KIND_RULES: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = [
    ("frontend", (".tsx", ".jsx", ".vue", ".svelte", ".css", ".scss", ".html", "static/", "components/",
                  "pages/", "ui/", "web/", "frontend/", "public/", "styles/"),
     ("ui", "frontend", "component", "page", "screen", "css", "react", "layout", "dashboard", "style")),
    ("infra", ("dockerfile", "docker", ".github/", "terraform", "infra/", "deploy", "makefile", ".sh",
               "compose", "k8s/", ".gitattributes", "pyproject.toml", "package.json"),
     ("docker", "deploy", "ci", "pipeline", "infra", "terraform", "kubernetes", "packaging", "bootstrap")),
    ("data", ("ml/", "notebook", ".ipynb", "data/", "etl", "embedding", "dataset", "corpus/"),
     ("dataset", "training", "embedding", "inference", "etl", "sql", "corpus", "benchmark")),
    ("debug", (), ("fix", "bug", "broken", "crash", "regression", "debug", "flaky", "hotfix")),
    ("refactor", (), ("refactor", "cleanup", "rename", "extract", "split", "simplify")),
    ("backend", (".py", ".go", ".rs", ".java", ".ts", ".js", "api/", "server/", "src/", "routes/", "db/",
                 "cli"),
     ("endpoint", "api", "server", "database", "route", "service", "backend", "cli", "loop", "runner")),
]


def _word_hits(hints: tuple[str, ...], text: str) -> int:
    hits = 0
    for h in hints:
        # short words must match whole ("ui" not "build"); longer ones may take a suffix.
        pattern = r"\b" + re.escape(h) + (r"\b" if len(h) <= 4 else "")
        if re.search(pattern, text):
            hits += 1
    return hits


def task_kind(task: dict[str, Any]) -> str:
    """Explicit `kind`, else inferred. Scope paths that are only tests or
    only docs decide tests/docs; otherwise the remaining paths (weighted
    double), the title, and lightly the description pick the kind."""
    explicit = str(task.get("kind") or "").strip().lower()
    if explicit in KINDS:
        return explicit
    scope = [str(p).lower() for p in task.get("scope") or []]
    tests = [p for p in scope if any(h in p for h in _TEST_PATH_HINTS)]
    docs = [p for p in scope if p not in tests and any(p.endswith(h) or h in p for h in _DOC_PATH_HINTS)]
    other = [p for p in scope if p not in tests and p not in docs]
    title = f" {task.get('title', '')} ".lower()
    desc = f" {task.get('description', '')} ".lower()
    if not other:
        if docs and not tests:
            return "docs"
        if tests and not docs:
            return "tests"
        if tests and docs:
            return "docs" if _word_hits(("doc", "readme", "write up", "guide"), title) else "tests"
    if _word_hits(("test", "tests", "coverage", "e2e", "pytest"), title) and len(tests) >= len(other):
        return "tests"
    paths = " ".join(other)
    best, best_score = "backend", 0.0
    for kind, path_hints, word_hints in _KIND_RULES:
        score = 2.0 * sum(1 for h in path_hints if h in paths)
        score += 1.5 * _word_hits(word_hints, title) + 0.5 * _word_hits(word_hints, desc)
        if kind in ("debug", "refactor"):
            score = 3.0 * _word_hits(word_hints, title)  # only an explicit title makes a task "debug"
        if score > best_score:
            best, best_score = kind, score
    return best


# ---------------------------------------------------------------------------
# board analysis
# ---------------------------------------------------------------------------

def _by_id(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {t["id"]: t for t in data.get("tasks", []) if "id" in t}


def deps_done(task: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> bool:
    for dep in task.get("depends_on") or []:
        if (by_id.get(dep) or {}).get("status") != "done":
            return False
    return True


def unlock_counts(data: dict[str, Any]) -> dict[str, int]:
    """For every task: how many not done tasks depend on it, directly or
    transitively. This is the critical path signal."""
    children: dict[str, list[str]] = {}
    for t in data.get("tasks", []):
        if t.get("status") == "done":
            continue
        for dep in t.get("depends_on") or []:
            children.setdefault(dep, []).append(t["id"])
    counts: dict[str, int] = {}
    for tid in _by_id(data):
        seen: set[str] = set()
        stack = list(children.get(tid, []))
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(children.get(cur, []))
        counts[tid] = len(seen)
    return counts


def _minutes(task: dict[str, Any]) -> float | None:
    try:
        start = datetime.fromisoformat(str(task["claimed_at"]))
        end = datetime.fromisoformat(str(task["done_at"]))
    except (KeyError, TypeError, ValueError):
        return None
    mins = (end - start).total_seconds() / 60
    return mins if mins > 0 else None


def history_speed(data: dict[str, Any], min_samples: int = 3) -> dict[tuple[str, str], float]:
    """(agent, kind) -> log2(kind average minutes / this agent's average),
    clamped to [-1, 1]. Positive = this agent is faster than usual on it.
    Only pairs with at least min_samples finished tasks are reported."""
    per_pair: dict[tuple[str, str], list[float]] = {}
    per_kind: dict[str, list[float]] = {}
    for t in data.get("tasks", []):
        if t.get("status") != "done":
            continue
        mins = _minutes(t)
        agent = t.get("agent") or agent_of(t.get("owner"))
        if mins is None or not agent:
            continue
        kind = task_kind(t)
        per_pair.setdefault((agent, kind), []).append(mins)
        per_kind.setdefault(kind, []).append(mins)
    out: dict[tuple[str, str], float] = {}
    for (agent, kind), samples in per_pair.items():
        if len(samples) < min_samples:
            continue
        kind_avg = sum(per_kind[kind]) / len(per_kind[kind])
        agent_avg = sum(samples) / len(samples)
        if agent_avg <= 0 or kind_avg <= 0:
            continue
        out[(agent, kind)] = max(-1.0, min(1.0, math.log2(kind_avg / agent_avg)))
    return out


def scopes_overlap(a: list[str], b: list[str]) -> bool:
    def norm(p: str) -> str:
        return str(p).strip().replace("\\", "/").rstrip("/")
    for x in a or []:
        for y in b or []:
            x2, y2 = norm(x), norm(y)
            if x2 == y2 or x2.startswith(y2 + "/") or y2.startswith(x2 + "/"):
                return True
    return False


# ---------------------------------------------------------------------------
# scoring and picking
# ---------------------------------------------------------------------------

def score_task(
    task: dict[str, Any],
    agent: str | None,
    profiles: dict[str, Any],
    unlocks: dict[str, int],
    history: dict[tuple[str, str], float],
    position: int,
) -> tuple[float, list[str]]:
    w = profiles.get("weights") or DEFAULT_WEIGHTS
    prof = profile_for(agent, profiles)
    tier = effective_tier(task)
    kind = task_kind(task)
    reasons: list[str] = []
    score = 0.0

    n = unlocks.get(task["id"], 0)
    if n:
        # log keeps a 30 task chain from drowning every other signal.
        part = w["unlocks"] * math.log2(1 + n)
        score += part
        reasons.append(f"unlocks {n} (+{part:.1f})")

    if kind in (prof.get("strengths") or []):
        score += w["strength"]
        reasons.append(f"{kind} is a strength (+{w['strength']:.1f})")

    cost = max(1, min(5, int(prof.get("cost") or 3)))
    preferred = 1 + (cost - 1) / 2  # cost 1 -> light, 3 -> standard, 5 -> heavy
    gap = abs(preferred - TIER_LEVEL[tier])
    if gap:
        part = w["cost_fit"] * gap
        score -= part
        reasons.append(f"{tier} task for cost {cost} agent (-{part:.1f})")

    if agent and agent in (task.get("agents") or []) and len(task.get("agents") or []) < len(KNOWN_AGENTS) - 1:
        score += w["pinned"]
        reasons.append(f"pinned to {agent} (+{w['pinned']:.1f})")

    speed = history.get((agent or "", kind))
    if speed:
        part = w["history"] * speed
        score += part
        reasons.append(f"history on {kind} ({part:+.1f})")

    score -= w["order"] * position
    return score, reasons


def router_mode() -> str:
    return (os.environ.get("CAUCE_ROUTER") or "router").strip().lower()


def rank_candidates(
    data: dict[str, Any],
    owner: str,
    profiles: dict[str, Any] | None = None,
    ignore_claims: bool = False,
    touched: dict[str, list[str]] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Returns (ranked, blocked). ranked entries: {task, score, reasons, tier,
    kind}, best first. blocked: human readable reasons for skipped tasks.
    ignore_claims=True skips the scope conflict check (dashboard preview).
    touched: claimed task id -> files its worktree REALLY changed so far
    (conflict prediction): a candidate that would collide with those is
    skipped too, even when the declared scopes looked disjoint."""
    profiles = profiles or load_profiles()
    by_id = _by_id(data)
    agent = agent_of(owner)
    claimed = [t for t in data.get("tasks", []) if t.get("status") == "claimed"]
    unlocks = unlock_counts(data)
    history = history_speed(data)
    fifo = router_mode() == "fifo"

    ranked: list[dict[str, Any]] = []
    blocked: list[str] = []
    for pos, task in enumerate(data.get("tasks", [])):
        if task.get("status") != "todo" or not deps_done(task, by_id):
            continue
        if not agent_allowed(task, owner):
            blocked.append(f"{task['id']} (agents: {task.get('agents')})")
            continue
        if not ignore_claims:
            clash = next((c for c in claimed if scopes_overlap(task.get("scope") or [], c.get("scope") or [])), None)
            if clash is not None:
                blocked.append(f"{task['id']} (scope overlaps claimed {clash['id']})")
                continue
            real = next((c for c in claimed
                         if scopes_overlap(task.get("scope") or [], (touched or {}).get(c["id"], []))), None)
            if real is not None:
                blocked.append(f"{task['id']} (claimed {real['id']} is really editing files in its scope)")
                continue
        if fifo:
            score, reasons = -float(pos), ["fifo mode: file order"]
        else:
            score, reasons = score_task(task, agent, profiles, unlocks, history, pos)
        ranked.append({
            "task": task,
            "score": round(score, 3),
            "reasons": reasons,
            "tier": effective_tier(task),
            "kind": task_kind(task),
        })
    ranked.sort(key=lambda e: e["score"], reverse=True)
    return ranked, blocked


def pick(data: dict[str, Any], owner: str, profiles: dict[str, Any] | None = None) -> dict[str, Any] | None:
    ranked, _ = rank_candidates(data, owner, profiles)
    return ranked[0] if ranked else None


# ---------------------------------------------------------------------------
# launch settings
# ---------------------------------------------------------------------------

def _env_pin(agent: str, what: str, dotenv: dict[str, str] | None) -> str:
    key = f"CAUCE_{agent.upper().replace('-', '_').replace('_AGENT', '')}_{what}"
    # Historic names kept working: CAUCE_CURSOR_CHEAP_MODEL pins cursor-agent.
    keys = [key]
    if agent in ("cursor-agent", "cursor") and what == "MODEL":
        keys = ["CAUCE_CURSOR_MODEL", "CAUCE_CURSOR_CHEAP_MODEL"]
    for k in keys:
        val = os.environ.get(k) or (dotenv or {}).get(k) or ""
        if val.strip():
            return val.strip()
    return ""


def launch_settings(
    agent: str,
    task: dict[str, Any],
    profiles: dict[str, Any] | None = None,
    dotenv: dict[str, str] | None = None,
) -> dict[str, str]:
    """{tier, model, effort, source} for launching `agent` on `task`.
    Precedence: env pin > agents.yaml tier table > (claude only) the
    task's own suggested_model alias > empty (CLI default)."""
    profiles = profiles or load_profiles()
    prof = profile_for(agent, profiles)
    tier = effective_tier(task)

    model = _env_pin(agent, "MODEL", dotenv)
    source = "env pin" if model else ""
    suggested = str(task.get("suggested_model") or "").strip()
    if not model and agent == "claude" and suggested and tier == base_tier(task):
        # Claude Code takes the board's aliases natively: respect the task
        # author's exact pick until a failure escalates it.
        model, source = suggested, "suggested_model"
    if not model:
        model = str((prof.get("models") or {}).get(tier) or "")
        source = f"agents.yaml {tier}" if model else ""
    if not model and agent == "claude":
        model = str(task.get("suggested_model") or "") or "haiku"
        source = "suggested_model"

    effort = _env_pin(agent, "EFFORT", dotenv) or str((prof.get("effort") or {}).get(tier) or "")
    return {"tier": tier, "model": model, "effort": effort, "source": source or "agent default"}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _cli() -> None:  # pragma: no cover - thin wrapper, exercised by hand
    import argparse
    import shutil
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from common import find_task, load_tasks, read_dotenv  # noqa: PLC0415

    parser = argparse.ArgumentParser(description="Inspect Cauce's router.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    pv = sub.add_parser("preview", help="what each agent would claim right now")
    pv.add_argument("--owner", default="you", help="base owner name (fleet style <owner>-<agent>)")
    pv.add_argument("--agents", nargs="*", help="agents to preview (default: installed ones)")
    ex = sub.add_parser("explain", help="tier, kind and model per agent for one task")
    ex.add_argument("task_id")
    args = parser.parse_args()

    data = load_tasks()
    profiles = load_profiles()
    dotenv = read_dotenv()
    if args.cmd == "preview":
        from local_config import enabled_agents  # noqa: PLC0415
        agents = args.agents or enabled_agents() or [a for a in profiles["agents"] if shutil.which(a)] or list(profiles["agents"])
        print(f"router mode: {router_mode()}")
        for agent in agents:
            ranked, blocked = rank_candidates(data, f"{args.owner}-{agent}", profiles)
            if not ranked:
                print(f"\n{agent}: nothing claimable" + (f" ({'; '.join(blocked)})" if blocked else ""))
                continue
            print(f"\n{agent}:")
            for e in ranked[:3]:
                s = launch_settings(agent, e["task"], profiles, dotenv)
                print(f"  {e['task']['id']} {e['task']['title'][:60]}")
                print(f"     score {e['score']:.2f} | {e['kind']}, {e['tier']} | model {s['model'] or 'default'}"
                      f"{' effort ' + s['effort'] if s['effort'] else ''}")
                print(f"     {'; '.join(e['reasons']) or 'no signals'}")
    else:
        task = find_task(data, args.task_id)
        if task is None:
            raise SystemExit(f"no task {args.task_id}")
        print(f"{task['id']}: {task['title']}")
        print(f"  kind {task_kind(task)} | base tier {base_tier(task)} | attempts {task.get('attempts') or 0}"
              f" | effective tier {effective_tier(task)}")
        for agent in profiles["agents"]:
            s = launch_settings(agent, task, profiles, dotenv)
            print(f"  {agent:13s} model={s['model'] or 'default':24s} effort={s['effort'] or '-':7s} ({s['source']})")


if __name__ == "__main__":
    _cli()
