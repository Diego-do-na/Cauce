"""Tool registry for the Cauce MCP server.

Every module in ``core/mcp/tools/`` registers its tools at import time and the
server discovers them all, so adding a tool (G03's graph, B03's library) means
writing a file there, never editing the server:

    from core.mcp.registry import tool

    @tool("locate")
    def locate(query: str, limit: int = 10) -> dict:
        \"\"\"First docstring line becomes the description the agent sees.\"\"\"
        ...

Tools are plain functions: FastMCP builds each input schema from the type
hints, and tests call them directly without an MCP client. Shared state (store,
script runner) comes from ``core.mcp.backend.get()``.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class Tool:
    name: str
    fn: Callable[..., Any]
    description: str
    order: int = 100


_REGISTRY: dict[str, Tool] = {}
_LOADED = False


def tool(name: str | None = None, *, description: str | None = None, order: int = 100):
    """Decorator registering ``fn`` as MCP tool ``name`` (default: the function
    name). ``order`` only sorts the tool list. Re-registering replaces."""
    def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
        tname = name or fn.__name__
        desc = description or inspect.cleandoc(fn.__doc__ or "").strip() or tname
        _REGISTRY[tname] = Tool(tname, fn, desc, order)
        return fn
    return deco


def unregister(name: str) -> None:
    _REGISTRY.pop(name, None)


def load_tools() -> None:
    """Import every module under core/mcp/tools/ (once)."""
    global _LOADED
    if _LOADED:
        return
    pkg = importlib.import_module(__package__ + ".tools")
    for mod in pkgutil.iter_modules(pkg.__path__):
        if not mod.name.startswith("_"):
            importlib.import_module(f"{pkg.__name__}.{mod.name}")
    _LOADED = True


def list_tools() -> list[Tool]:
    load_tools()
    return sorted(_REGISTRY.values(), key=lambda t: (t.order, t.name))


def get(name: str) -> Tool:
    load_tools()
    return _REGISTRY[name]
