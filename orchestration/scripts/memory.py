"""
memory.py: the project's shared memory, so agents stop relearning the same
lessons ("the sandbox needs X", "never import Y", "tests need conftest").

Stored as a `memory:` list inside tasks.yaml, so it travels exactly like the
board (same lock, same retries, same shared board for the whole team):

    memory:
    - id: M003
      text: "Run pytest with -p no:cacheprovider inside the sandbox"
      paths: [src/exhibit_a/sandbox/]
      kinds: [backend]
      source: T019
      at: '2026-12-10T05:00:00+00:00'

Fed two ways:
  1. automatically: finish_task.py reads the "## Lessons" section (or lines
     starting with LESSON:) of the agent's .cauce-handoff.md;
  2. by hand:  cauce remember "text" [--path src/x/] [--kind backend]

Read selectively: relevant_memory() gives a task only the entries whose paths
touch its scope or whose kind matches, plus a few project wide ones, within a
character budget. The full memory never floods a context window.
"""

from __future__ import annotations

import argparse
import re
from typing import Any

from router import scopes_overlap, task_kind

MAX_ENTRIES = 200          # oldest automatic entries are dropped past this
PROMPT_BUDGET_CHARS = 1800
PROMPT_MAX_ITEMS = 10


def _next_id(entries: list[dict[str, Any]]) -> str:
    n = 0
    for e in entries:
        m = re.match(r"M(\d+)$", str(e.get("id", "")))
        if m:
            n = max(n, int(m.group(1)))
    return f"M{n + 1:03d}"


def add_entry(data: dict[str, Any], text: str, paths: list[str] | None = None,
              kinds: list[str] | None = None, source: str = "human", at: str = "") -> dict[str, Any] | None:
    """Append one entry unless the same text is already there. Returns it (or None)."""
    text = " ".join(str(text).split())
    if not text:
        return None
    entries = data.setdefault("memory", []) or []
    data["memory"] = entries
    if any(" ".join(str(e.get("text", "")).split()).lower() == text.lower() for e in entries):
        return None
    entry = {"id": _next_id(entries), "text": text[:400], "paths": list(paths or []),
             "kinds": list(kinds or []), "source": source, "at": at}
    entries.append(entry)
    if len(entries) > MAX_ENTRIES:
        # drop the oldest automatic entries first; human ones are kept
        auto = [e for e in entries if e.get("source") != "human"]
        for e in auto[: len(entries) - MAX_ENTRIES]:
            entries.remove(e)
    return entry


def extract_lessons(notes: str) -> list[str]:
    """Lines under a '## Lessons' (or Gotchas / Memory) heading, or lines that
    start with LESSON:. Bullets and numbering are stripped."""
    lessons: list[str] = []
    in_section = False
    for raw in (notes or "").splitlines():
        line = raw.strip()
        if re.match(r"^#{1,4}\s*(lessons?|gotchas?|memory|lecciones)\b", line, re.I):
            in_section = True
            continue
        if line.startswith("#"):
            in_section = False
            continue
        m = re.match(r"^(?:[*\-+]\s*)?LESSON:\s*(.+)$", line, re.I)
        if m:
            lessons.append(m.group(1).strip())
            continue
        if in_section and line:
            cleaned = re.sub(r"^(?:[*\-+]|\d+[.)])\s*", "", line).strip()
            if cleaned:
                lessons.append(cleaned)
    return lessons[:8]


def relevant_memory(task: dict[str, Any], data: dict[str, Any],
                    budget: int = PROMPT_BUDGET_CHARS, max_items: int = PROMPT_MAX_ITEMS) -> list[dict[str, Any]]:
    entries = data.get("memory") or []
    if not entries:
        return []
    scope = task.get("scope") or []
    kind = task_kind(task)
    scored = []
    for pos, e in enumerate(entries):
        if e.get("source") == task.get("id"):
            continue  # its own lessons are already in its handoff
        paths, kinds = e.get("paths") or [], e.get("kinds") or []
        score = 0.0
        if paths and scopes_overlap(paths, scope):
            score += 3
        if kind in kinds:
            score += 2
        if not paths and not kinds:
            score += 1  # project wide
        if e.get("source") in (task.get("depends_on") or []):
            score += 2.5  # lessons from the work this task builds on
        if score == 0:
            continue
        scored.append((score, pos, e))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)  # best, then newest
    out, used = [], 0
    for _, _, e in scored:
        cost = len(e.get("text", "")) + 12
        if len(out) >= max_items or used + cost > budget:
            break
        out.append(e)
        used += cost
    return out


def _cli() -> None:  # pragma: no cover - thin wrapper
    from common import CauceError, assert_main_checkout, fail, load_tasks, now_iso, push_tasks_with_retry

    parser = argparse.ArgumentParser(description="Cauce project memory.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("remember")
    r.add_argument("text")
    r.add_argument("--path", action="append", default=[])
    r.add_argument("--kind", action="append", default=[])
    sub.add_parser("memory")
    f = sub.add_parser("forget")
    f.add_argument("entry_id")
    args = parser.parse_args()
    try:
        if args.cmd == "memory":
            entries = load_tasks().get("memory") or []
            if not entries:
                print("project memory is empty (agents add lessons in their handoff; or: cauce remember \"...\")")
            for e in entries:
                where = ", ".join((e.get("paths") or []) + (e.get("kinds") or [])) or "project wide"
                print(f"{e['id']}  [{where}]  {e['text']}  ({e.get('source')})")
            return
        assert_main_checkout()
        if args.cmd == "remember":
            holder: dict[str, Any] = {}

            def mutate(data: dict[str, Any]) -> dict[str, Any]:
                holder["e"] = add_entry(data, args.text, args.path, args.kind, "human", now_iso())
                return data
            push_tasks_with_retry(mutate, commit_message="chore(memory): remember")
            print(f"saved as {holder['e']['id']}" if holder.get("e") else "already in memory")
        else:
            def drop(data: dict[str, Any]) -> dict[str, Any]:
                before = len(data.get("memory") or [])
                data["memory"] = [e for e in data.get("memory") or [] if e.get("id") != args.entry_id]
                if len(data["memory"]) == before:
                    raise CauceError(f"no memory entry {args.entry_id}")
                return data
            push_tasks_with_retry(drop, commit_message=f"chore(memory): forget {args.entry_id}")
            print(f"forgot {args.entry_id}")
    except CauceError as exc:
        fail(str(exc))


if __name__ == "__main__":
    _cli()
