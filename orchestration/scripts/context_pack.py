"""
context_pack.py: a compact map of the code an agent is about to touch, built
without any model call, so it does not burn thousands of tokens exploring
the repo before writing its first line.

For a task it produces:
  1. a project map: top level folders with file counts;
  2. the public interface (signatures only) of the files its dependencies
     changed, so it calls what exists instead of guessing or re-reading;
  3. the files that already exist in its own scope, with their signatures.

Signatures come from Python's ast (.py) and light regexes for TS/JS, Go and
Rust. Everything is capped by a character budget.
"""

from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path
from typing import Any

BUDGET_CHARS = 3500
MAX_SIGS_PER_FILE = 14
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next", "target"}

_TS_RE = re.compile(r"^\s*export\s+(?:default\s+)?(?:async\s+)?(?:function\*?|class|const|let|interface|type|enum)\s+[\w$]+[^{=]*")
_GO_RE = re.compile(r"^func\s+[^{]+")
_RS_RE = re.compile(r"^\s*pub\s+(?:async\s+)?(?:fn|struct|enum|trait|type)\s+[^{;]+")


def _py_signatures(source: str) -> list[str]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    sigs: list[str] = []

    def fn_sig(node: ast.AST, prefix: str = "") -> str:
        args = ast.unparse(node.args)  # type: ignore[attr-defined]
        ret = f" -> {ast.unparse(node.returns)}" if getattr(node, "returns", None) else ""  # type: ignore[attr-defined]
        kw = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
        return f"{prefix}{kw} {node.name}({args}){ret}"  # type: ignore[attr-defined]

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            sigs.append(fn_sig(node))
        elif isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            bases = ", ".join(ast.unparse(b) for b in node.bases)
            sigs.append(f"class {node.name}({bases})" if bases else f"class {node.name}")
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                        not sub.name.startswith("_") or sub.name == "__init__"):
                    sigs.append(fn_sig(sub, "    "))
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name.isupper():
                sigs.append(f"{name} = ...")
    return sigs


def signatures(path: Path) -> list[str]:
    try:
        if path.stat().st_size > 400_000:
            return []
        source = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    suffix = path.suffix.lower()
    if suffix == ".py":
        sigs = _py_signatures(source)
    elif suffix in (".ts", ".tsx", ".js", ".jsx", ".mjs"):
        sigs = [m.group(0).strip().rstrip("(").strip() for line in source.splitlines() if (m := _TS_RE.match(line))]
    elif suffix == ".go":
        sigs = [m.group(0).strip() for line in source.splitlines() if (m := _GO_RE.match(line))]
    elif suffix == ".rs":
        sigs = [m.group(0).strip() for line in source.splitlines() if (m := _RS_RE.match(line))]
    else:
        return []
    return sigs[:MAX_SIGS_PER_FILE]


def _tracked_files(root: Path) -> list[str]:
    r = subprocess.run(["git", "ls-files"], cwd=root, capture_output=True, text=True, check=False)
    if r.returncode == 0 and r.stdout.strip():
        return r.stdout.splitlines()
    out = []
    for p in root.rglob("*"):
        if p.is_file() and not any(part in SKIP_DIRS for part in p.parts):
            out.append(str(p.relative_to(root)))
    return out


def _project_map(files: list[str], limit: int = 20) -> str:
    counts: dict[str, int] = {}
    for f in files:
        top = f.split("/", 1)[0] + ("/" if "/" in f else "")
        counts[top] = counts.get(top, 0) + 1
    items = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
    return ", ".join(f"{k} ({v})" if k.endswith("/") else k for k, v in items)


def _in_scope(path: str, scope: list[str]) -> bool:
    for s in scope:
        s = s.rstrip("/")
        if path == s or path.startswith(s + "/"):
            return True
    return False


def _is_test(path: str) -> bool:
    p = path.lower()
    return "test" in p.split("/")[-1] or p.startswith("tests/") or "/tests/" in p


def build_context_pack(task: dict[str, Any], data: dict[str, Any], root: Path | None,
                       budget: int = BUDGET_CHARS) -> str:
    if root is None or not Path(root).is_dir():
        return ""
    root = Path(root)
    files = _tracked_files(root)
    if not files:
        return ""
    by_id = {t["id"]: t for t in data.get("tasks", []) if "id" in t}
    lines = ["## Map of the code you will touch (generated, signatures only)",
             f"Project: {_project_map(files)}"]
    used = sum(len(x) for x in lines)

    def add_file(rel: str) -> bool:
        nonlocal used
        sigs = signatures(root / rel)
        block = f"{rel}" + ("".join(f"\n    {s}" for s in sigs) if sigs else "")
        if used + len(block) > budget:
            return False
        lines.append(block)
        used += len(block) + 1
        return True

    dep_files: list[str] = []
    for dep_id in task.get("depends_on") or []:
        dep = by_id.get(dep_id) or {}
        for f in (dep.get("handoff") or {}).get("files") or []:
            if f not in dep_files and not _is_test(f) and (root / f).is_file():
                dep_files.append(f)
    if dep_files:
        lines.append("From your dependencies (call these, do not rewrite them):")
        for f in dep_files[:12]:
            if not add_file(f):
                break

    scope = task.get("scope") or []
    own = [f for f in files if _in_scope(f, scope) and f not in dep_files]
    if own:
        lines.append("Already in your scope:")
        for f in own[:15]:
            if not add_file(f):
                break
    if len(lines) <= 2:
        return ""
    return "\n".join(lines)
