"""Persistent lessons over Store's YAML mirror and local memory.

Project lessons are global, task lessons use the legacy scope/kind/dependency
filter, and work notes belong to a single task (including on resume).
Use one Store connection per worker and pass the target checkout as root.
"""

from __future__ import annotations

import sys
import unicodedata
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..store import Store, main_checkout

# scripts/memory.py imports router as a top-level CLI sibling.
_scripts = str(Path(__file__).resolve().parents[2] / "scripts")
if _scripts not in sys.path:
    sys.path.insert(0, _scripts)
import memory as legacy  # noqa: E402


Entry = dict[str, Any]
extract_lessons = legacy.extract_lessons


def _normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split()).rstrip(".! ")


def _similar(a: str, b: str) -> bool:
    if a == b:
        return True
    # Avoid conflating short commands and changes to numbers or negation.
    if min(len(a), len(b)) < 20:
        return False

    def critical(s: str) -> list[str]:
        return [w for w in s.split() if any(c.isdigit() or c in "/=_" for c in w) or w.startswith("-")
                or w in {"no", "not", "never", "nunca", "sin", "without"}]

    matcher = SequenceMatcher(None, a, b, autojunk=False)
    return (matcher.real_quick_ratio() >= .92 and matcher.quick_ratio() >= .92
            and critical(a) == critical(b) and matcher.ratio() >= .92)


def _layer(entry: Entry) -> str:
    if entry.get("task_id"):
        return "work"
    return "task" if entry.get("paths") or entry.get("kinds") else "project"


def _audience(entry: Entry) -> tuple:
    return (entry.get("task_id"), frozenset(entry["paths"]), frozenset(entry["kinds"]))


class MemoryStore:
    def __init__(self, store: Store, root: Path | str | None = None):
        self.store = store
        self.root = Path(root) if root is not None else main_checkout()

    def remember(self, text: str, paths: list[str] | None = None,
                 kinds: list[str] | None = None, source: str = "human",
                 at: str = "", *, task_id: str | None = None) -> Entry | None:
        """Save locally. Like scripts.memory.add_entry, return None for duplicates."""
        if task_id is not None and not task_id.strip():
            raise ValueError("work notes require a nonempty task_id")
        entry = legacy.add_entry({}, text, paths, kinds, source,
                                 at or datetime.now(timezone.utc).isoformat(timespec="seconds"))
        if not entry:
            return None
        key = _normalize(entry["text"])
        if not key:
            return None
        # Mnnn belongs to the shared board and can be allocated by another checkout.
        entry["id"] = "local-" + uuid4().hex
        if task_id:
            entry["task_id"] = task_id
        entry["layer"] = _layer(entry)
        audience = _audience(entry)
        self.store.ensure_fresh()
        with self.store.transaction():
            for old in self.store.list_memory():
                if _audience(old) == audience and _similar(key, _normalize(old["text"])):
                    return None
            self.store.upsert_memory(entry)
        return entry

    def _live_paths(self, entry: Entry) -> list[str]:
        return [p for p in entry["paths"] if (self.root / p).exists()]

    def expire(self) -> list[str]:
        """Remove stale local lessons. Board rows stay mirrored but are filtered
        on every read, so a pull or a different checkout can revive them.
        """
        removed = []
        with self.store.transaction():
            for entry in self.store.list_memory(origin="local"):
                if entry["paths"] and not self._live_paths(entry):
                    self.store.delete_memory(entry["id"])
                    removed.append(entry["id"])
        return removed

    def record_avoided_failure(self, memory_id: str) -> None:
        """Record explicit feedback independently of automatic delivery counts."""
        with self.store.transaction():
            if not any(e["id"] == memory_id for e in self.store.list_memory()):
                raise KeyError(memory_id)
            key = f"memory.avoided.{memory_id}"
            self.store.set_meta(key, int(self.store.get_meta(key, "0")) + 1)

    def relevant_memory(self, task: Entry, budget: int = legacy.PROMPT_BUDGET_CHARS,
                        max_items: int = legacy.PROMPT_MAX_ITEMS, *,
                        delivered: bool = False) -> list[Entry]:
        """Preview ranked entries, or count only the final selection on delivery."""
        self.store.ensure_fresh()
        work, lessons = [], []
        for entry in self.store.list_memory():
            if not entry["text"].strip():
                continue
            if entry["paths"]:
                entry["paths"] = self._live_paths(entry)
                if not entry["paths"]:
                    continue
            entry["layer"] = _layer(entry)
            if entry["layer"] == "work":
                if entry["task_id"] == task.get("id"):
                    work.append(entry)
            else:
                lessons.append(entry)

        # Apply the legacy relevance order before the shared budget. Keep that
        # order for equal feedback, with the newest work notes first.
        ranked = work[::-1] + legacy.relevant_memory(
            task, {"memory": lessons}, budget=sys.maxsize, max_items=len(lessons))
        for entry in ranked:
            entry["avoided"] = int(self.store.get_meta(f"memory.avoided.{entry['id']}", "0"))
        ranked.sort(key=lambda e: (e["avoided"], e["uses"]), reverse=True)

        selected = []
        seen = []
        for entry in ranked:
            if len(selected) >= max_items:
                break
            cost = len(entry["text"]) + 12
            if cost > budget:
                continue
            key = _normalize(entry["text"])
            if any(_similar(key, previous) for previous in seen):
                continue
            seen.append(key)
            selected.append(entry)
            budget -= cost

        if delivered:
            with self.store.transaction():
                for entry in selected:
                    self.store.bump_memory_use(entry["id"])
                    entry["uses"] += 1
        return selected

    def deliver(self, task: Entry, budget: int = legacy.PROMPT_BUDGET_CHARS,
                max_items: int = legacy.PROMPT_MAX_ITEMS) -> tuple[list[str], list[str]]:
        """Return v1 (project_memory, context.task_memory) and count deliveries."""
        project, scoped = [], []
        for entry in self.relevant_memory(task, budget, max_items, delivered=True):
            target = project if entry["layer"] == "project" else scoped
            target.append(entry["text"])
        return project, scoped
