"""Section registry for the next_task payload.

A section is a provider that fills ONE slot of the payload (``target``). Every
module in ``core/payload/sections/`` registers its sections at import time, and
the builder discovers them all, so adding a section (G03's graph, B03's library)
means writing a file there, never editing the builder:

    from core.payload.registry import register

    @register("graph", target="context.graph", budget=2000, priority=10)
    def build(ctx, budget):
        return {...}          # or None: "nothing to contribute"

When several sections share a target, the highest ``priority`` that returns a
non-None value wins (lower ones are fallbacks). The builder trims every value to
its section's ``budget`` (characters of serialized JSON) and catches provider
errors, so a broken optional section never breaks ``next_task``.
"""

from __future__ import annotations

import importlib
import pkgutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

# Payload slots a section may fill, in the payload's (stable-first) order.
TARGETS = ("rules", "project_memory", "library",
           "context.task_memory", "context.deps_handoffs", "context.graph")

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"


@dataclass
class Ctx:
    """Everything a section may read. ``data`` is a parsed tasks.yaml
    (``tasks`` + ``memory``); ``root`` the checkout to map (may be None)."""
    task: dict[str, Any]
    data: dict[str, Any]
    root: Path | None
    commit: str
    store: Any = None

    @property
    def by_id(self) -> dict[str, dict[str, Any]]:
        return {str(t["id"]): t for t in self.data.get("tasks") or [] if isinstance(t, dict) and "id" in t}


@dataclass(frozen=True)
class Section:
    name: str
    target: str
    build: Callable[[Ctx, int], Any]
    budget: int
    priority: int = 0
    # Extra input the payload depends on that (commit, task, board) don't capture
    # (e.g. a library index version). Folded into the cache fingerprint.
    cache_key: Callable[[Ctx], str] | None = None


_REGISTRY: dict[str, Section] = {}
_LOADED = False


def register(name: str, *, target: str, budget: int, priority: int = 0,
             cache_key: Callable[[Ctx], str] | None = None):
    """Decorator registering ``fn(ctx, budget) -> value | None`` as a section.
    Re-registering a name replaces it (safe on module reload)."""
    if target not in TARGETS:
        raise ValueError(f"unknown payload target {target!r}; expected one of {TARGETS}")
    if budget <= 0:
        raise ValueError("section budget must be positive")

    def deco(fn: Callable[[Ctx, int], Any]) -> Callable[[Ctx, int], Any]:
        _REGISTRY[name] = Section(name, target, fn, budget, priority, cache_key)
        return fn
    return deco


def unregister(name: str) -> None:
    _REGISTRY.pop(name, None)


def load_sections() -> None:
    """Import every module under core/payload/sections/ (once)."""
    global _LOADED
    if _LOADED:
        return
    from . import sections as pkg  # noqa: PLC0415
    for mod in pkgutil.iter_modules(pkg.__path__):
        if not mod.name.startswith("_"):
            importlib.import_module(f"{pkg.__name__}.{mod.name}")
    _LOADED = True


def sections() -> list[Section]:
    """Registered sections in payload order, then by descending priority."""
    load_sections()
    return sorted(_REGISTRY.values(), key=lambda s: (TARGETS.index(s.target), -s.priority, s.name))


def script(name: str):
    """Import a module from orchestration/scripts/ (router, memory, context_pack, prompt)."""
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    return importlib.import_module(name)
