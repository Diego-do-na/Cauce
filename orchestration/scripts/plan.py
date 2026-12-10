"""
plan.py: `cauce plan SPEC.md [--apply]`. Drafts a whole board from a spec with
the helper agent (standard tier: planning deserves more than a summary model).

The model gets the spec, Cauce's mechanical rules (HOW_CAUCE_WORKS.md) and
the task style (EXAMPLE_PROMPTS.md), and must answer with JSON tasks:
title, description (BUILD / VERIFY / DOCS), scope, depends_on, test_paths,
tier, kind, agents. The draft is validated (cycles, broken edges, empty
scopes, parallel overlaps) and printed. Nothing is written unless --apply.

Test files named in test_paths are NOT written by this command: ask an agent
to write them first (HOW_CAUCE_WORKS.md section 5), or drop the test_paths.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

from validate_board import check_board

ORCH = Path(__file__).resolve().parents[1]


def _read(p: Path, limit: int) -> str:
    try:
        return p.read_text(encoding="utf-8")[:limit]
    except OSError:
        return ""


def build_plan_prompt(spec: str, existing: list[dict[str, Any]]) -> str:
    rules = _read(ORCH / "HOW_CAUCE_WORKS.md", 12_000)
    style = _read(ORCH / "EXAMPLE_PROMPTS.md", 6_000)
    have = "\n".join(f"{t['id']}: {t.get('title')} [{t.get('status')}]" for t in existing) or "none"
    return (
        "You turn a project spec into a task board for parallel coding agents.\n"
        "Answer with ONLY a JSON array, no prose, no code fence. Each item:\n"
        '{"key": "short unique key", "title": "...", "description": "(a) BUILD ... (b) VERIFY ... (c) DOCS ...",'
        ' "scope": ["paths or dir/ prefixes"], "depends_on": ["keys of earlier items"],'
        ' "test_paths": [], "tier": "light|standard|heavy", "kind": "frontend|backend|tests|docs|infra|data|refactor|debug",'
        ' "agents": []}\n'
        "Rules: the first task scaffolds the project and makes the test runner resolve imports; "
        "every real ordering is a depends_on edge; tasks that can run in parallel must have disjoint scopes; "
        "each task is one agent session; leave agents empty unless a task truly needs a specific CLI. "
        "Prefer 8 to 25 tasks for a hackathon.\n\n"
        f"EXISTING TASKS (do not duplicate):\n{have}\n\n"
        f"HOW CAUCE WORKS:\n{rules}\n\nTASK STYLE:\n{style}\n\nSPEC:\n{spec}"
    )


def parse_plan(text: str) -> list[dict[str, Any]]:
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        raise ValueError("the helper did not answer with a JSON array")
    items = json.loads(text[start:end + 1])
    if not isinstance(items, list) or not items:
        raise ValueError("empty plan")
    return items


def to_board(items: list[dict[str, Any]], first_number: int = 1) -> list[dict[str, Any]]:
    """Plan items -> board tasks with real ids (T###), depends_on remapped."""
    ids = {}
    for i, it in enumerate(items):
        ids[str(it.get("key") or i)] = f"T{first_number + i:03d}"
    tasks = []
    for i, it in enumerate(items):
        tasks.append({
            "id": f"T{first_number + i:03d}",
            "title": str(it.get("title") or f"task {i + 1}"),
            "description": str(it.get("description") or ""),
            "scope": [str(p) for p in it.get("scope") or []],
            "depends_on": [ids.get(str(d), str(d)) for d in it.get("depends_on") or []],
            "test_paths": [str(p) for p in it.get("test_paths") or []],
            "tier": it.get("tier") if it.get("tier") in ("light", "standard", "heavy") else "",
            "kind": str(it.get("kind") or ""),
            "agents": [str(a) for a in it.get("agents") or []],
            "status": "todo",
        })
    return tasks


def main() -> None:
    from common import CauceError, fail, load_tasks  # noqa: PLC0415
    from headless import run_headless  # noqa: PLC0415

    parser = argparse.ArgumentParser(description="Draft a board from a spec with the helper agent.")
    parser.add_argument("spec")
    parser.add_argument("--apply", action="store_true", help="add the drafted tasks to the board")
    parser.add_argument("--from-json", help="skip the model: use a plan JSON file you already have")
    args = parser.parse_args()

    try:
        data = load_tasks()
        existing = data.get("tasks", [])
        if args.from_json:
            raw = Path(args.from_json).read_text(encoding="utf-8")
        else:
            spec = Path(args.spec).expanduser().read_text(encoding="utf-8")
            print("asking the helper agent for a plan (can take a couple of minutes)...")
            raw = run_headless(build_plan_prompt(spec, existing), tier="standard", timeout=900)
            if not raw:
                raise CauceError("no helper agent answered (cauce init to pick one, or use --from-json)")
            Path("/tmp/cauce-plan.json").write_text(raw, encoding="utf-8")
        start = max([int(t["id"][1:]) for t in existing if str(t.get("id", "")).startswith("T")
                     and t["id"][1:].isdigit()] or [0]) + 1
        tasks = to_board(parse_plan(raw), start)
    except (OSError, ValueError, CauceError) as exc:
        fail(str(exc))
        return

    errors, warnings = check_board({"tasks": existing + tasks})
    for t in tasks:
        deps = ", ".join(t["depends_on"]) or "-"
        print(f"{t['id']}  [{t['kind'] or '?'}/{t['tier'] or '?'}]  after {deps:14s} {t['title']}")
        print(f"        scope: {', '.join(t['scope'])}")
    for e in errors:
        print(f"ERROR   {e}")
    for w in warnings:
        print(f"warning {w}")
    if errors:
        fail("the draft has errors; fix the spec or edit the JSON (/tmp/cauce-plan.json) and use --from-json")
        return
    if not args.apply:
        print(f"\n{len(tasks)} tasks drafted. Re-run with --apply to add them"
              + ("" if args.from_json else " (or edit /tmp/cauce-plan.json and use --from-json ... --apply)"))
        return

    from add_task import add_task  # noqa: PLC0415
    real: dict[str, str] = {}
    for t in tasks:
        new_id = add_task(title=t["title"], description=t["description"], scope=t["scope"],
                          depends_on=[real.get(d, d) for d in t["depends_on"]],
                          test_paths=t["test_paths"], agents=t["agents"], tier=t["tier"],
                          kind=t["kind"] if t["kind"] in ("frontend", "backend", "tests", "docs", "infra", "data",
                                                          "refactor", "debug") else "")
        real[t["id"]] = new_id
        print(f"added {new_id}: {t['title']}")


if __name__ == "__main__":
    main()
