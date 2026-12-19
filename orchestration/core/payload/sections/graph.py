"""``context.graph`` from the persistent graph index (G02's ``core.graph_index``).

Returns ``{"index_commit", "slice", "impact", "modules"}`` for the task:

- ``slice``: source of the definitions in the task's scope, then of its
  dependencies' scope (the code it will call), within the section budget.
- ``impact``: what a change to the scope can break, as ``path:qualname``
  entries OUTSIDE the scope (transitive callers), files first-seen order.
- ``modules``: one line per touched module: G04's stored summary when it is
  current, else the module docstring's first line.

Returns None (so sections/context_pack.py's fallback is used) when there is no
store, no checkout, the index is empty, or it knows nothing about the task.
The section never reindexes: ``finish`` / ``python -m core.graph_index
reindex --changed`` keep the index fresh, and ``index_commit`` says how old it
is. Its cache key is the index revision, so a reindex invalidates the cached
payload.

The helpers (``open_index``, ``ref``, ``impact_refs``, ``module_summary``) are
shared with the MCP tools in core/mcp/tools/graph.py."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, Iterable

from ..registry import Ctx, register

MAX_IMPACT = 40
MAX_MODULES = 8
SLICE_SHARE = 0.65  # of the section budget; the rest is impact + modules + keys


# ---------------------------------------------------------------------------
# shared helpers (also used by core/mcp/tools/graph.py)
# ---------------------------------------------------------------------------

def open_index(store: Any, root: Path | str | None):
    """A GraphIndex over ``store``, or None if there is nothing to query."""
    if store is None or root is None or not Path(root).is_dir():
        return None
    if not store.graph_files():
        return None
    from ...graph_index import GraphIndex  # noqa: PLC0415 - heavy import (pydantic, cauce_graph)
    return GraphIndex(store, root)


def index_revision(store: Any) -> str:
    if store is None:
        return ""
    return f"{store.get_meta('graph.version', '')}/{store.get_meta('graph.revision', '')}"


def node_table(store: Any) -> dict[str, dict[str, Any]]:
    return {n["id"]: n for n in store.graph_nodes()}


def ref(node: dict[str, Any] | None, node_id: str) -> str:
    """``path:qualname`` for a node (just ``path`` for a module node)."""
    if node is None:
        return node_id
    name = node.get("name") or ""
    if node.get("kind") == "module" or not name or name == "<module>":
        return node["path"]
    return f"{node['path']}:{name}"


def _norm(paths: Iterable[str]) -> list[str]:
    out = []
    for p in paths:
        p = str(p).strip()
        if p:
            out.append(Path(p).as_posix())
    return out


def in_scope(path: str, scope: Iterable[str]) -> bool:
    path = Path(path).as_posix()
    for s in _norm(scope):
        if s in (".", "") or path == s or path.startswith(s.rstrip("/") + "/"):
            return True
    return False


def transitive_callers(index: Any, node_ids: Iterable[str]) -> list[str]:
    """Node IDs that (transitively) call any of ``node_ids`` (seeds included)."""
    seen = list(dict.fromkeys(node_ids))
    pending, known = list(seen), set(seen)
    while pending:
        for caller in index.callers(pending.pop()):
            if caller not in known:
                known.add(caller)
                seen.append(caller)
                pending.append(caller)
    return seen


def impact_refs(index: Any, targets: Iterable[str], nodes: dict[str, dict[str, Any]] | None = None,
                exclude_scope: Iterable[str] = ()) -> list[str]:
    """``path:qualname`` of everything a change to ``targets`` (paths,
    directories or ``py:``/``js:`` node IDs) can affect, minus entries inside
    ``exclude_scope``. Deduplicated, sorted by path."""
    targets = _norm(targets)
    ids = [t for t in targets if t.startswith(("py:", "js:"))]
    paths = [t for t in targets if t not in ids]
    found: list[str] = list(index.impact(paths)) if paths else []
    if ids:
        found += transitive_callers(index, ids)
    nodes = nodes if nodes is not None else node_table(index.store)
    exclude = list(exclude_scope)
    out: dict[str, None] = {}
    for nid in found:
        node = nodes.get(nid)
        if node is not None and exclude and in_scope(node["path"], exclude):
            continue
        out[ref(node, nid)] = None
    return sorted(out, key=lambda r: (r.split(":", 1)[0], r))


def module_summary(store: Any, root: Path | str | None, path: str) -> str:
    """G04's stored summary if still current, else the module docstring's
    first line (Python), else ""."""
    if store is not None:
        try:
            current = store.graph_file_hash(path)
            got = store.get_summary(path, current) if current else None
        except Exception:  # noqa: BLE001 - summaries are best effort
            got = None
        if got:
            return " ".join(got.split())
    if root is None or not path.endswith(".py"):
        return ""
    try:
        text = (Path(root) / path).read_text(encoding="utf-8", errors="replace")
        doc = ast.get_docstring(ast.parse(text)) or ""
    except (OSError, SyntaxError, ValueError):
        return ""
    for line in doc.splitlines():
        if line.strip():
            return " ".join(line.split())[:200]
    return ""


# ---------------------------------------------------------------------------
# the section
# ---------------------------------------------------------------------------

def _dep_scope(ctx: Ctx) -> list[str]:
    by_id = ctx.by_id
    out: list[str] = []
    for dep in ctx.task.get("depends_on") or []:
        out += [s for s in (by_id.get(str(dep)) or {}).get("scope") or [] if s not in out]
    return out


@register("graph", target="context.graph", budget=2000, priority=10,
          cache_key=lambda ctx: index_revision(ctx.store))
def build(ctx: Ctx, budget: int) -> dict[str, Any] | None:
    index = open_index(ctx.store, ctx.root)
    if index is None:
        return None
    scope = _norm(ctx.task.get("scope") or [])
    deps = [p for p in _norm(_dep_scope(ctx)) if p not in scope]
    nodes = node_table(ctx.store)
    indexed = {n["path"] for n in nodes.values()}

    scope_files = sorted(p for p in indexed if in_scope(p, scope)) if scope else []
    dep_files = sorted(p for p in indexed if in_scope(p, deps) and p not in scope_files) if deps else []
    if not scope_files and not dep_files:
        return None

    room = int(budget * SLICE_SHARE)
    parts = []
    if scope_files:
        parts.append(index.slice(scope, room))
    left = room - sum(len(p) for p in parts)
    if dep_files and left > 200:
        parts.append(index.slice(deps, left))
    text = "\n\n".join(p for p in parts if p)

    impact = impact_refs(index, scope, nodes, exclude_scope=scope)[:MAX_IMPACT] if scope_files else []

    modules = []
    for path in list(dict.fromkeys(scope_files + dep_files + [r.split(":", 1)[0] for r in impact])):
        if len(modules) >= MAX_MODULES:
            break
        summary = module_summary(ctx.store, ctx.root, path)
        if summary:
            modules.append({"path": path, "summary": summary})

    return {"index_commit": index.index_commit or ctx.commit or "unknown",
            "slice": text, "impact": impact, "modules": modules}
