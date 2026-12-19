"""Budgeted source excerpts for graph nodes."""
from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .schemas.graph import CodeGraph
from .build import MAX_FILE_BYTES, _read_regular

MAX_SLICE_CHARS = 16_000


@dataclass(frozen=True)
class SliceFunction:
    node: str
    file: str
    start: int
    end: int
    truncated: bool = False


@dataclass(frozen=True)
class CodeSlice:
    text: str
    functions: tuple[SliceFunction, ...]
    truncated: bool

    def to_json(self) -> dict[str, Any]:
        return {
            "chars": len(self.text),
            "truncated": self.truncated,
            "functions": [
                {"node": f.node, "file": f.file, "start": f.start, "end": f.end, "truncated": f.truncated}
                for f in self.functions
            ],
        }


def _read_lines(root: Path, rel: str) -> list[str] | None:
    """Lines of ``root/rel``, refusing symlinks, non-regular files and escapes from root."""
    if Path(rel).is_absolute() or ".." in Path(rel).parts:
        return None
    base = os.path.realpath(root)
    full = os.path.realpath(os.path.join(base, rel))
    if os.path.commonpath([base, full]) != base:
        return None
    current = base
    for part in Path(rel).parts:
        current = os.path.join(current, part)
        if os.path.islink(current):
            return None
    data, _ = _read_regular(full, MAX_FILE_BYTES)
    return None if data is None else data.decode("utf-8", "replace").splitlines()


def build_slice(graph: CodeGraph, root: Path, ids: Iterable[str], *,
                max_chars: int = MAX_SLICE_CHARS) -> CodeSlice:
    """Keep input order and suppress nested duplicates. Count headers and line numbers."""
    nodes = {n.id: n for n in graph.nodes}
    order = list(dict.fromkeys(ids))
    # Visit enclosing spans first, then emit in input order.
    selected = [nodes[key] for key in order if key in nodes]
    spans = set()
    ends: dict[str, int] = {}
    for node in sorted(selected, key=lambda n: (n.file, n.start, -n.end)):
        if node.end > ends.get(node.file, 0):
            ends[node.file] = node.end
            spans.add(node.id)
    cache: dict[str, list[str] | None] = {}
    bodies: dict[str, tuple[str, SliceFunction]] = {}
    budget = max_chars
    truncated = False
    for node_id in order:
        if node_id not in spans:
            continue
        node = nodes[node_id]
        if budget <= 0:
            truncated = True
            break
        if node.file not in cache:
            cache[node.file] = _read_lines(root, node.file)
        lines = cache[node.file]
        if lines is None:
            truncated = True
            continue
        title = f"--- {node.file}:{node.start}-{node.end} {node.name}\n"
        rows = [f"{n}: {lines[n - 1]}\n" for n in range(node.start, min(node.end, len(lines)) + 1)]
        text = title + "".join(rows)
        cut = False
        if len(text) > budget:
            cut = True
            kept = title
            for row in rows:
                if len(kept) + len(row) + 20 > budget:
                    break
                kept += row
            text = kept + "... [truncated]\n"
            if len(text) > budget:
                truncated = True
                continue
        truncated = truncated or cut
        budget -= len(text)
        bodies[node_id] = (text, SliceFunction(node_id, node.file, node.start, node.end, cut))
    kept_order = [n for n in order if n in bodies]
    text = "".join(bodies[n][0] for n in kept_order)
    return CodeSlice(
        text=text,
        functions=tuple(bodies[n][1] for n in kept_order),
        truncated=truncated,
    )
