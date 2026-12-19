"""Parse a bounded source manifest in an offline, read-only Node container."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess

from .build import MAX_FILE_BYTES, MAX_FILES, MAX_TOTAL_BYTES, discover
from .schemas.graph import CodeGraph, EntryPoint, SkippedFile

IMAGE = "cauce-graph-node:5.7.2"
BUILDER = Path(__file__).with_name("js").joinpath("graph_builder.js")
MAX_OUTPUT_BYTES = 10 * 1024 * 1024

_JS_EXTENSIONS = (".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx")


def _validate(raw: object) -> CodeGraph:
    if not isinstance(raw, dict) or raw.get("schema_version") != "1":
        raise ValueError("invalid JavaScript graph schema")
    entry_points = raw.pop("entry_points", [])
    if not isinstance(entry_points, list) or len(entry_points) > 10000:
        raise ValueError("invalid JavaScript entry points")
    if len(json.dumps(raw, separators=(",", ":"))) > MAX_OUTPUT_BYTES:
        raise ValueError("JavaScript graph output is oversized")
    graph = CodeGraph.model_validate(raw)
    graph.entries = [EntryPoint.model_validate(item) for item in entry_points]
    return graph


def build_js_graph(root: str | Path, *, image: str = IMAGE, timeout: float = 120.0,
                   max_files: int = MAX_FILES, max_file_bytes: int = MAX_FILE_BYTES,
                   max_total_bytes: int = MAX_TOTAL_BYTES) -> CodeGraph:
    files, skipped, truncated = discover(
        root, extensions=_JS_EXTENSIONS, max_files=max_files,
        max_file_bytes=max_file_bytes, max_total_bytes=max_total_bytes,
        skip_dirs={"dist", "build"},
    )
    sources = []
    for rel, data in files:
        try:
            sources.append({"rel": rel, "source": data.decode("utf-8")})
        except UnicodeDecodeError:
            skipped.append(SkippedFile(file=rel, reason="invalid UTF-8"))
    if not sources:
        return CodeGraph(skipped=skipped, truncated=truncated).bind(root)
    builder = BUILDER.read_text(encoding="utf-8")
    manifest = json.dumps({"files": sources})
    command = [
        "docker", "run", "--rm", "-i", "--network", "none", "--read-only",
        "--tmpfs", "/tmp:rw,size=64m,mode=1777", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--pull=never", "--memory=512m", "--pids-limit=64", image, "node", "-e", builder, "--", "--from-stdin",
    ]
    proc = subprocess.run(command, input=manifest.encode("utf-8"), capture_output=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"JavaScript graph builder failed: {proc.stderr.decode(errors='replace')[-2000:]}")
    if len(proc.stdout) > MAX_OUTPUT_BYTES:
        raise ValueError("JavaScript graph output is oversized")
    try:
        raw = json.loads(proc.stdout)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("malformed JavaScript graph output") from exc
    graph = _validate(raw)
    allowed = {source["rel"] for source in sources}
    if not graph.files or set(graph.files) - allowed or any(n.file not in allowed for n in graph.nodes):
        raise ValueError("invalid files in JavaScript graph")
    graph.skipped.extend(skipped)
    graph.truncated |= truncated
    return graph.bind(root)
