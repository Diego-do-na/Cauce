"""Task impact and test selection using the G02 call graph."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
import re

from ..graph_index import GraphIndex
from ..store import Store
from cauce_graph.build import discover
from cauce_graph.js_graph import _JS_EXTENSIONS
from ..payload.registry import script


def find_conflict(task: dict, others, index: GraphIndex | None = None) -> dict | None:
    """Return the first conflicting peer. Pass claimed tasks as others at claim time."""
    scope = task.get("scope") or []
    overlap = script("router").scopes_overlap
    impact = None
    for other in others:
        if other is task or (task.get("id") and task["id"] == other.get("id")):
            continue
        peer = other.get("scope") or []
        if overlap(scope, peer):
            return other
        if index is not None:
            if impact is None:
                impact = set(index.impact(scope))
            if impact and not impact.isdisjoint(index.impact(peer)):
                return other
    return None


_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.M)


def changed_ranges(patch: str) -> tuple[list[range], list[range]]:
    """Old and new line ranges from a single file's git diff -U0."""
    before, after = [], []
    for old, removed, new, added in _HUNK.findall(patch):
        for spans, start, count in ((before, old, removed), (after, new, added)):
            if count != "0":
                spans.append(range(int(start), int(start) + int(count or 1)))
    return before, after


def _is_test(path: str) -> bool:
    file = Path(path)
    if file.suffix == ".py":
        return file.name.startswith("test_") or file.name.endswith("_test.py")
    return file.suffix in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"} and (
        file.stem.endswith((".test", ".spec")) or "__tests__" in file.parts
    )


def affected_tests(index: GraphIndex, changes: dict[str, list[range]]) -> list[str]:
    """Walk callers from changed definitions. Module-level edits affect the file."""
    nodes = index.locate("")
    paths = {n["id"]: n["path"] for n in nodes}
    selected = {p for p in changes if _is_test(p)}
    seeds = set()
    for path, spans in changes.items():
        definitions = [n for n in nodes if n["path"] == path and n["kind"] != "module"]
        for span in spans:
            hits = [n for n in definitions
                    if n["line_start"] < span.stop and n["line_end"] >= span.start]
            if not hits:
                seeds.update(index.impact([path]))
                break
            seeds.update(n["id"] for n in hits)

    pending = list(seeds)
    while pending:
        node = pending.pop()
        path = paths.get(node)
        if path and _is_test(path):
            selected.add(path)
        for caller in index.callers(node):
            if caller not in seeds:
                seeds.add(caller)
                pending.append(caller)
    return sorted(selected)


def tests_for_diff(worktree: Path, patches: dict[str, str],
                   read_base: Callable[[str], str | None]) -> list[str]:
    """Reconstruct the old sources at the merge base, even if main advanced.

    Keep the branch out of the shared index. Stage just the languages in the
    diff so Python changes in mixed projects need no JavaScript Docker image.
    """
    before, after = {}, {}
    for path, patch in patches.items():
        old, new = changed_ranges(patch)
        if old:
            before[path] = old
        if new:
            after[path] = new

    extensions = (".py",) if any(p.endswith(".py") for p in patches) else ()
    if any(p.endswith(_JS_EXTENSIONS) for p in patches):
        extensions += _JS_EXTENSIONS
    files, _, truncated = discover(worktree, extensions=extensions)
    if truncated:
        raise ValueError("graph discovery truncated")

    selected = set()
    with TemporaryDirectory() as tmp, Store.open(":memory:", rebuild=False) as store:
        root = Path(tmp)
        for path, data in files:
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        index = GraphIndex(store, root)
        if after:
            index.reindex(changed=True)
            selected.update(affected_tests(index, after))
        if before:
            for path in before.keys() | after.keys():
                target = root / path
                if not target.resolve().is_relative_to(root.resolve()):
                    raise ValueError("invalid diff path")
                source = read_base(path)
                if source is not None:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(source, encoding="utf-8")
                else:
                    target.unlink(missing_ok=True)
            index.reindex(changed=True)
            selected.update(affected_tests(index, before))
    return sorted(p for p in selected if (worktree / p).is_file())
