"""locate, impact and slice: query the persistent code graph (core.graph_index)
instead of scanning the repo. All three read the store's graph tables (built
by ``python -m core.graph_index reindex``) and the main checkout's source;
they never reindex, and every answer carries the ``index_commit`` it is from."""

from __future__ import annotations

from typing import Any

import importlib

from .. import backend
from ..registry import tool

NO_INDEX = ("the graph index is empty; build it from orchestration/ with "
            "`python -m core.graph_index reindex`")
MAX_SLICE = 16_000


def _helpers():
    """core.payload.sections.graph, imported lazily: importing a submodule of
    core.payload.sections at import time rebinds ``core.payload.sections``
    (also an exported function) and breaks ``from core.payload import sections``
    in modules imported later."""
    return importlib.import_module("...payload.sections.graph", __package__)


def _index():
    be = backend.get()
    index = _helpers().open_index(be.store, be.root)
    if index is None:
        raise ValueError(NO_INDEX)
    return index


def _targets(value: list[str] | str) -> list[str]:
    items = [value] if isinstance(value, str) else list(value or [])
    items = [str(v).strip() for v in items if str(v).strip()]
    if not items:
        raise ValueError("give at least one path, directory or node id")
    return items


@tool("locate", order=50)
def locate(query: str, limit: int = 20) -> dict[str, Any]:
    """Optional: find where a symbol or file lives, without grepping. Case-
    insensitive substring match on node ids (py:module:Qual.name,
    js:module:name) and repo-relative paths. Returns matches with id, kind,
    path, line_start, line_end and ref (path:qualname); pass an id or a path
    to impact or slice."""
    query = (query or "").strip()
    if not query:
        raise ValueError("query is empty")
    index, g = _index(), _helpers()
    hits = index.locate(query)
    # Exact names first, then definitions before modules, then by path.
    q = query.casefold()
    hits.sort(key=lambda h: (str(h.get("name") or "").casefold() != q, h.get("kind") == "module",
                             h["path"], h.get("line_start") or 0))
    limit = max(1, int(limit))
    return {"index_commit": index.index_commit,
            "matches": [dict(h, ref=g.ref(h, h["id"])) for h in hits[:limit]],
            "total": len(hits), "truncated": len(hits) > limit}


@tool("impact", order=55)
def impact(targets: list[str]) -> dict[str, Any]:
    """Optional: what a change can break. targets are repo-relative paths,
    directories or node ids from locate; returns the definitions in them and
    every transitive caller as path:qualname entries, plus the files involved
    (the ones whose tests to run)."""
    index = _index()
    refs = _helpers().impact_refs(index, _targets(targets))
    files = sorted({r.split(":", 1)[0] for r in refs})
    return {"index_commit": index.index_commit, "impact": refs, "files": files}


@tool("slice", order=60)
def slice(scope: list[str], budget: int = 8000) -> dict[str, Any]:  # noqa: A001 - MCP tool name
    """Optional: the source of the code you need, within a character budget.
    scope is repo-relative paths, directories or node ids from locate;
    definitions come with their file and line numbers. Cheaper than reading
    whole files."""
    index = _index()
    budget = max(0, min(int(budget), MAX_SLICE))
    text = index.slice(_targets(scope), budget)
    return {"index_commit": index.index_commit, "slice": text, "chars": len(text)}
