"""Pick library resources (``library/``, B01) for a task: by stack, kind and
tags, within a character budget.

Stdlib only; reads ``<root>/library`` through B01's validator, loaded with
importlib (it is not a package). Selection is deterministic: the same library
and task always give the same items, in the same order (score desc, id asc).

Scoring: a resource must match the task's stack or tags to be picked at all.
``score = 3 * |stack overlap| + |tag overlap|``; a ``kind`` filter, when given,
is strict. The task's stack is inferred from its scope (extensions, path
segments) and its title/description words, intersected with the stacks the
library actually knows."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from typing import Any, Iterable

EXT_STACK = {
    ".py": "python", ".pyi": "python", ".js": "javascript", ".mjs": "javascript",
    ".ts": "typescript", ".tsx": "typescript", ".jsx": "javascript", ".rs": "rust",
    ".go": "go", ".java": "java", ".rb": "ruby", ".sh": "zsh", ".zsh": "zsh",
    ".yaml": "yaml", ".yml": "yaml", ".json": "json", ".sql": "sql",
    ".html": "html", ".css": "css", ".md": "markdown",
}
_WORD = re.compile(r"[a-z0-9][a-z0-9._+-]*")
STACK_WEIGHT = 3


def _load_validator(root: Path):
    path = root / "library" / "validate.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("cauce_library_validate_deliver", path)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_resources(root: Path | str | None) -> list[dict[str, Any]]:
    """Valid resources of ``<root>/library`` (with ``body``), sorted by id.
    Invalid files are skipped; a missing library gives ``[]``."""
    if root is None:
        return []
    root = Path(root)
    libdir = root / "library"
    try:
        mod = _load_validator(root)
        if mod is None or not libdir.is_dir():
            return []
        out = []
        for path in mod.iter_resource_files(libdir):
            meta, errors = mod.parse_resource(path, root=libdir)
            if meta is not None and not errors:
                out.append(meta)
        return sorted(out, key=lambda r: r["id"])
    except Exception:  # noqa: BLE001 - an optional section must not break next_task
        return []


def index_version(root: Path | str | None) -> str:
    """Fingerprint of the library contents (for the payload cache key)."""
    return "|".join(f"{r['id']}:{r.get('hash', '')}" for r in load_resources(root))


def _words(text: str) -> set[str]:
    return set(_WORD.findall(text.lower()))


def infer_stack(task: dict[str, Any], known: Iterable[str]) -> list[str]:
    """Stacks of the library that the task touches or mentions."""
    tokens: set[str] = set()
    for p in task.get("scope") or []:
        p = str(p)
        suffix = Path(p).suffix.lower()
        if suffix in EXT_STACK:
            tokens.add(EXT_STACK[suffix])
        for seg in p.replace("\\", "/").split("/"):
            tokens |= _words(seg)
    tokens |= _words(f"{task.get('title') or ''} {task.get('description') or ''}")
    return sorted(set(known) & tokens)


def score(resource: dict[str, Any], stack: set[str], words: set[str]) -> int:
    s = STACK_WEIGHT * len(stack & set(resource.get("stack") or []))
    return s + len(words & set(resource.get("tags") or []))


def select(resources: list[dict[str, Any]], task: dict[str, Any] | None = None, *,
           stack: Iterable[str] | None = None, kind: str | None = None,
           tags: Iterable[str] | None = None, limit: int | None = None,
           budget: int | None = None) -> list[dict[str, Any]]:
    """Contract ``library_item`` dicts for the best resources.

    ``stack`` / ``tags`` override what is inferred from ``task``. ``budget`` is
    in characters of serialized JSON for the whole list; a resource that does
    not fit is skipped (smaller, lower-ranked ones may still fit)."""
    task = task or {}
    known = {s for r in resources for s in r.get("stack") or []}
    wanted = {s.lower() for s in stack} if stack is not None else set(infer_stack(task, known))
    if tags is not None:
        words = {t.lower() for t in tags}
    else:
        scope = " ".join(str(p) for p in task.get("scope") or [])
        words = _words(f"{task.get('title') or ''} {task.get('description') or ''} {scope}")
    ranked = []
    for r in resources:
        if kind and r.get("kind") != kind:
            continue
        s = score(r, wanted, words)
        if s > 0:
            ranked.append((-s, r["id"], r))
    ranked.sort(key=lambda t: t[:2])
    out: list[dict[str, Any]] = []
    used = 2  # "[]"
    for _, _, r in ranked:
        if limit is not None and len(out) >= limit:
            break
        item = {"id": r["id"], "kind": r["kind"], "title": r["title"],
                "body": r.get("body", ""), "stack": list(r.get("stack") or [])}
        cost = len(json.dumps(item, ensure_ascii=False)) + 1
        if budget is not None and used + cost > budget:
            continue
        out.append(item)
        used += cost
    return out


def deliver(root: Path | str | None, task: dict[str, Any] | None = None, **kw: Any) -> list[dict[str, Any]]:
    return select(load_resources(root), task, **kw)
