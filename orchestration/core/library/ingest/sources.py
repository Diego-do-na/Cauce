"""Collect completed task handoffs and lessons from ``core.store.Store``."""

from __future__ import annotations

import datetime as _dt
import sys
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from ...store import Store

# Reuse existing lesson extractor (scripts/memory.py via core.memory).
_ORCH_DIR = Path(__file__).resolve().parents[3]
_SCRIPTS_DIR = _ORCH_DIR / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
import memory as _legacy_memory  # noqa: E402

extract_lessons = _legacy_memory.extract_lessons


def _norm_key(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split()).rstrip(".! ")


def _is_transient_note(text: str) -> bool:
    stripped = text.strip()
    return not stripped or stripped.lower().startswith("[human note]")


def _strip_lessons_section(notes: str) -> str:
    """Return handoff notes excluding ``## Lessons`` and ``[human note]`` lines."""
    out: list[str] = []
    in_lessons = False
    for raw in (notes or "").splitlines():
        line = raw.strip()
        if line.lower().startswith("[human note]"):
            continue
        if line.startswith("#"):
            low = line.lstrip("#").strip().lower()
            if any(low.startswith(h) for h in ("lesson", "gotcha", "memory", "lecciones")):
                in_lessons = True
                continue
            in_lessons = False
        if in_lessons:
            continue
        if line.lower().startswith(("lesson:", "- lesson:", "* lesson:")):
            continue
        out.append(raw)
    return "\n".join(out).strip()


def _iso_prefix(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (_dt.datetime, _dt.date)):
        return value.isoformat()
    return str(value).strip()


@dataclass
class EvidenceItem:
    """Single reusable lesson or handoff insight gathered for a retro."""

    text: str
    task_id: str | None = None
    task_title: str = ""
    paths: list[str] = field(default_factory=list)
    kinds: list[str] = field(default_factory=list)
    memory_id: str | None = None
    uses: int = 0
    origin: str = "handoff"  # "handoff" | "memory" | "handoff_file"
    at: str = ""


@dataclass
class TaskSnapshot:
    """Compact summary of a completed task and its handoff."""

    task_id: str
    title: str
    scope: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    commits: list[str] = field(default_factory=list)
    summary: str = ""
    done_at: str = ""
    lessons: list[str] = field(default_factory=list)


@dataclass
class RetroCorpus:
    """All inputs gathered from finished tasks and shared memory."""

    tasks: list[TaskSnapshot] = field(default_factory=list)
    items: list[EvidenceItem] = field(default_factory=list)


def collect_retro_inputs(
    store: Store,
    *,
    task_ids: Iterable[str] | None = None,
    since: str | None = None,
    include_memory: bool = True,
    extra_handoffs: Iterable[tuple[str, str]] | None = None,
) -> RetroCorpus:
    """Gather handoffs and lessons from finished tasks (``status='done'``) and
    reusable memory entries in ``store``.

    - Ignores unfinished tasks (``todo``, ``claimed``, ``in_progress``).
    - Ignores M01 task-private work notes (memory rows with ``task_id`` set)
      and transient ``[human note]`` entries.
    - Deduplicates identical lessons appearing in both a task's handoff and
      the ``memory`` table while preserving usage counts and provenance.
    """
    store.ensure_fresh()
    wanted_ids = {str(tid) for tid in task_ids} if task_ids is not None else None
    since_str = since.strip() if since else None

    all_tasks = store.list_tasks()
    non_done_ids = {str(t["id"]) for t in all_tasks if t.get("status") != "done"}
    done_tasks = [t for t in all_tasks if t.get("status") == "done"]
    done_by_id = {str(t["id"]): t for t in done_tasks}

    corpus = RetroCorpus()
    seen_items: dict[str, EvidenceItem] = {}

    def _add_item(item: EvidenceItem) -> None:
        if _is_transient_note(item.text):
            return
        key = _norm_key(item.text)
        if not key:
            return
        existing = seen_items.get(key)
        if existing is not None:
            # Merge provenance and keep higher usage signal.
            for p in item.paths:
                if p not in existing.paths:
                    existing.paths.append(p)
            for k in item.kinds:
                if k not in existing.kinds:
                    existing.kinds.append(k)
            if item.uses > existing.uses:
                existing.uses = item.uses
            if not existing.memory_id and item.memory_id:
                existing.memory_id = item.memory_id
            if not existing.task_id and item.task_id:
                existing.task_id = item.task_id
                existing.task_title = item.task_title
            return
        seen_items[key] = item
        corpus.items.append(item)

    selected_done_ids: set[str] = set()
    for t in done_tasks:
        tid = str(t["id"])
        if wanted_ids is not None and tid not in wanted_ids:
            continue
        done_at = _iso_prefix(t.get("done_at"))
        if since_str and (not done_at or done_at < since_str):
            continue
        selected_done_ids.add(tid)

        handoff = t.get("handoff") or {}
        if not isinstance(handoff, dict):
            handoff = {}
        notes = str(handoff.get("notes") or "")
        card = str(handoff.get("card") or "").strip()
        files = [str(f) for f in (handoff.get("files") or []) if f]
        commits = [str(c) for c in (handoff.get("commits") or []) if c]
        scope = [str(s) for s in (t.get("scope") or []) if s]
        title = str(t.get("title") or tid)

        lessons = [ln for ln in extract_lessons(notes) if not _is_transient_note(ln)]
        summary = card or _strip_lessons_section(notes)
        snap = TaskSnapshot(
            task_id=tid,
            title=title,
            scope=scope,
            files=files,
            commits=commits,
            summary=summary[:600],
            done_at=done_at,
            lessons=lessons,
        )
        corpus.tasks.append(snap)

        paths = list(dict.fromkeys(scope + files))
        for lesson in lessons:
            _add_item(
                EvidenceItem(
                    text=lesson,
                    task_id=tid,
                    task_title=title,
                    paths=list(paths),
                    origin="handoff",
                    at=done_at,
                )
            )
        # If a completed task wrote substantive handoff notes/card without a
        # formal Lessons heading, still include its distilled summary.
        if not lessons and len(summary.strip()) >= 40:
            first_para = summary.strip().splitlines()[0].lstrip("#").strip()
            if len(first_para) < 25:
                first_para = " ".join(
                    ln.strip() for ln in summary.strip().splitlines() if ln.strip()
                )[:280]
            if first_para:
                _add_item(
                    EvidenceItem(
                        text=first_para,
                        task_id=tid,
                        task_title=title,
                        paths=list(paths),
                        origin="handoff",
                        at=done_at,
                    )
                )

    if include_memory:
        for entry in store.list_memory():
            # Skip M01 task-private work notes.
            if entry.get("task_id"):
                continue
            text = str(entry.get("text") or "").strip()
            if _is_transient_note(text):
                continue
            source = str(entry.get("source") or "").strip()
            if source in non_done_ids:
                continue
            if wanted_ids is not None and source not in wanted_ids:
                continue
            at = _iso_prefix(entry.get("at"))
            if since_str:
                in_selected_task = source in selected_done_ids
                if not in_selected_task and (not at or at < since_str):
                    continue
            src_task = done_by_id.get(source)
            paths = [str(p) for p in (entry.get("paths") or []) if p]
            if src_task:
                for p in src_task.get("scope") or []:
                    if str(p) not in paths:
                        paths.append(str(p))
            _add_item(
                EvidenceItem(
                    text=text,
                    task_id=source if src_task else (source if source and source != "human" else None),
                    task_title=str(src_task.get("title") or "") if src_task else "",
                    paths=paths,
                    kinds=[str(k) for k in (entry.get("kinds") or []) if k],
                    memory_id=str(entry.get("id") or "") or None,
                    uses=int(entry.get("uses") or 0),
                    origin="memory",
                    at=at,
                )
            )

    if extra_handoffs:
        for label, content in extra_handoffs:
            for lesson in extract_lessons(content):
                _add_item(
                    EvidenceItem(
                        text=lesson,
                        task_id=label or None,
                        task_title=label or "",
                        origin="handoff_file",
                    )
                )

    return corpus
