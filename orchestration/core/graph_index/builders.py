"""Adapters for G01's whole-repository builders."""
from __future__ import annotations

import ast
import base64
import json
import posixpath
import zlib
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

from cauce_graph import CodeGraph, build_js_graph
from cauce_graph.build import _Builder, module_names


# Persist only data, never executable pickles. AST fields vary by Python version.
_TYPES = {k: v for k, v in vars(ast).items() if isinstance(v, type) and issubclass(v, ast.AST)}


def _encode(value):
    if isinstance(value, ast.AST):
        return {"type": type(value).__name__, "attrs": vars(value)}
    if isinstance(value, bytes):
        return {"bytes": value.hex()}
    if isinstance(value, complex):
        return {"complex": str(value)}
    if value is Ellipsis:
        return {"ellipsis": True}
    raise TypeError(type(value))


def _decode(obj):
    if "attrs" in obj:
        return _TYPES[obj["type"]](**obj["attrs"])
    if "bytes" in obj:
        return bytes.fromhex(obj["bytes"])
    if "complex" in obj:
        return complex(obj["complex"])
    if "ellipsis" in obj:
        return Ellipsis
    return obj


def python_graph(files, dirty, cached, updates):
    # _Builder parses in its constructor. Restore unchanged trees before the
    # global definition pass, including when package boundaries have moved.
    from cauce_graph.build import _Module

    builder = _Builder([(p, data) for p, data in files.items() if p in dirty])
    parsed = {m.rel: m.tree for m in builder.modules.values()}
    builder.modules.clear()
    names = module_names(list(files))
    for path, data in files.items():
        if path in dirty:
            tree = parsed.get(path)
            raw = json.dumps(tree, default=_encode, separators=(",", ":")).encode()
            updates[path] = base64.b64encode(zlib.compress(raw, 1)).decode()
        else:
            raw = zlib.decompress(base64.b64decode(cached(path)))
            tree = json.loads(raw, object_hook=_decode)
        if tree is not None:
            name = names[path]
            builder.modules[name] = _Module(name, path, tree, data.count(b"\n") + 1)
    builder.define()
    builder.infer_types()
    builder.link()
    return builder.result([], False)


def javascript_graph(files, dirty, cached, updates):
    # Keep the Docker boundary. G01 emits external dotted targets when the
    # imported module isn't in the batch. Bind those against the full index.
    nodes, edges = [], []
    batch = sorted(files.keys() & dirty)
    if batch:
        with TemporaryDirectory() as root:
            for path in batch:
                target = Path(root, path)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(files[path])
            graph = build_js_graph(root)
        by_file = {p: CodeGraph(files=[p]) for p in batch}
        owners = {}
        for node in graph.nodes:
            owners[node.id] = node.file
            by_file[node.file].nodes.append(node)
        for edge in graph.edges:
            by_file[owners[edge.src]].edges.append(edge)
        for path, part in by_file.items():
            updates[path] = part.model_dump_json()

    for path in files:
        part = CodeGraph.model_validate_json(updates[path] if path in updates else cached(path))
        nodes.extend(part.nodes)
        edges.extend(part.edges)
    owners = {n.id: n.file for n in nodes}
    modules = {n.file: n.module for n in nodes}
    for edge in edges:
        if edge.kind == "external":
            module, _, name = edge.dst.rpartition(".")
            if module.startswith("."):
                parent = posixpath.dirname(owners[edge.src])
                base = posixpath.normpath(posixpath.join(parent, module))
                suffixes = ("", ".ts", ".js", ".mjs", ".cjs", "/index.ts", "/index.js")
                module = next((modules[base + s] for s in suffixes if base + s in modules), "")
            target = f"{module}:{name}"
            if module and target in owners:
                edge.kind, edge.dst = "call", target
        elif edge.dst not in owners:
            edge.kind, edge.dst = "external", edge.dst.replace(":", ".")
    return CodeGraph(files=list(files), nodes=nodes, edges=edges)


def rows(language, graph):
    """Preserve complete call sites in node data alongside the store's unique edges."""
    nodes, edges = defaultdict(list), defaultdict(list)
    sources = {}
    for node in graph.nodes:
        key = f"{language}:{node.id}"
        row = dict(id=key, language=language, name=node.name, kind=node.kind,
                   line_start=node.start, line_end=node.end, node=node.model_dump(), calls=[])
        nodes[node.file].append(row)
        sources[node.id] = row
    for edge in graph.edges:
        source = sources[edge.src]
        source["calls"].append(edge.model_dump())
        dst = edge.dst if edge.kind in ("external", "unresolved") else f"{language}:{edge.dst}"
        edges[source["node"]["file"]].append(dict(src=source["id"], dst=dst, kind=edge.kind))
    return nodes, edges
