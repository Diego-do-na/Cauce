"""Persistent checkout index. Public IDs are py:module:name or js:module:name."""
from __future__ import annotations

import hashlib
from pathlib import Path
import subprocess
import sys

from ..store import Store

# The monorepo also runs directly from a checkout without installing G01.
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "libs/cauce_graph"))
from cauce_graph import CodeGraph, GraphEdge, GraphNode
from cauce_graph.build import discover
from cauce_graph.js_graph import _JS_EXTENSIONS
from .builders import javascript_graph, python_graph, rows

_VERSION = f"1-{sys.implementation.cache_tag}"
_CACHE = "graph.cache."


def _git(root, *args):
    proc = subprocess.run(["git", "-C", str(root), "rev-parse", *args],
                          capture_output=True, text=True)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _blob(data, algorithm):
    return hashlib.new(algorithm, f"blob {len(data)}\0".encode() + data).hexdigest()


def _paths(value):
    return [value] if isinstance(value, (str, Path)) else list(value)


class GraphIndex:
    def __init__(self, store: Store, root: str | Path):
        self.store = store
        self.root = Path(root).resolve()

    @property
    def index_commit(self) -> str:
        return self.store.get_meta("graph.index_commit", "")

    def reindex(self, changed: bool = False) -> list[str]:
        """Return parsed and removed paths. Hash working bytes, including unstaged edits."""
        store = self.store
        revision = store.get_meta("graph.revision")
        old = store.graph_files()
        commit = _git(self.root, "--verify", "HEAD")
        algorithm = _git(self.root, "--show-object-format") or "sha1"
        groups = {}
        for lang, extensions, skip in (("py", (".py",), set()), ("js", _JS_EXTENSIONS, {"dist", "build"})):
            files, _, truncated = discover(self.root, extensions=extensions, skip_dirs=skip)
            if truncated:
                raise ValueError("graph discovery truncated, previous index retained")
            groups[lang] = dict(files)
        hashes = {p: _blob(data, algorithm) for files in groups.values() for p, data in files.items()}
        removed = old.keys() - hashes.keys()
        reuse = changed and store.get_meta("graph.version") == _VERSION
        if reuse:
            cached_paths = {row[0][len(_CACHE):] for row in store.conn.execute(
                "SELECT key FROM meta WHERE key GLOB 'graph.cache.*'")}
            reuse = old.keys() <= cached_paths
        dirty = {p for p in hashes if not reuse or hashes[p] != old.get(p)}
        updates, writes = {}, {}

        def cached(path):
            return store.get_meta(_CACHE + path)

        for lang, build in (("py", python_graph), ("js", javascript_graph)):
            files = groups[lang]
            deleted = any(p.endswith(".py" if lang == "py" else _JS_EXTENSIONS) for p in removed)
            if not dirty.intersection(files) and not deleted:
                continue
            graph = build(files, dirty, cached, updates)
            nodes, edges = rows(lang, graph)
            for path in files:
                if path not in dirty:
                    previous = {n["id"]: n for n in store.graph_nodes(path)}
                    current = {n["id"]: dict(n, path=path) for n in nodes[path]}
                    if previous == current:
                        continue
                writes[path] = (nodes[path], edges[path])

        # Parsing (including Docker) must never block the board's write lock.
        with store.transaction() as conn:
            if store.get_meta("graph.revision") != revision:
                raise RuntimeError("concurrent reindex, retry")
            for path in removed:
                store.remove_graph_file(path)
                conn.execute("DELETE FROM meta WHERE key=?", (_CACHE + path,))
            for path, (nodes, edges) in writes.items():
                store.upsert_graph_file(path, hashes[path], nodes, edges)
            for path, data in updates.items():
                store.set_meta(_CACHE + path, data)
            store.set_meta("graph.version", _VERSION)
            store.set_meta("graph.index_commit", commit)
            store.set_meta("graph.revision", int(revision or 0) + 1)
        return sorted(dirty | removed)

    def locate(self, text: str) -> list[dict]:
        """Literal case-insensitive search by symbol or repository-relative path."""
        needle = text.casefold()
        return [{k: row[k] for k in ("id", "language", "name", "kind", "path", "line_start", "line_end")}
                for row in self.store.graph_nodes()
                if needle in row["id"].casefold() or needle in row["path"].casefold()]

    def callers(self, node: str) -> list[str]:
        keys = [node] if node.startswith(("py:", "js:")) else ["py:" + node, "js:" + node]
        return sorted({e["src"] for key in keys for e in self.store.graph_edges(dst=key)
                       if e["kind"] not in ("external", "unresolved")})

    def _graph(self, include_edges=True):
        # A single SQLite read keeps nodes and call sites on the same revision.
        nodes, edges = [], []
        for row in self.store.graph_nodes():
            nodes.append(GraphNode.model_validate(dict(row["node"], id=row["id"])))
            if include_edges:
                for call in row["calls"]:
                    if call["kind"] not in ("external", "unresolved"):
                        dst = f"{row['language']}:{call['dst']}"
                        edges.append(GraphEdge.model_validate(dict(call, src=row["id"], dst=dst)))
        files = sorted({node.file for node in nodes})
        return CodeGraph(files=files, nodes=nodes, edges=edges).bind(self.root)

    def impact(self, paths) -> list[str]:
        return self._graph().impact(_paths(paths))

    def slice(self, scope, budget: int = 16_000) -> str:
        """Accept paths, directories and qualified node IDs. Prioritize scoped definitions."""
        graph = self._graph(include_edges=False)
        targets = {Path(p).as_posix() for p in _paths(scope)}
        selected = [n for n in graph.nodes if n.id in targets or n.file in targets
                    or any(p.as_posix() in targets for p in Path(n.file).parents)]
        defined = {n.file for n in selected if n.kind != "module"}
        ids = [n.id for n in selected if n.kind != "module" or n.file not in defined or n.id in targets]
        return graph.slice(ids, budget)
