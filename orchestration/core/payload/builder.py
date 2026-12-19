"""build_task_payload(): the next_task payload (contract 1.0) for one claimed task.

    from core.payload import build_task_payload
    payload = build_task_payload("C04", store=st, root=worktree)   # validated dict

Order is fixed by the contract (stable first): schema_version, rules,
project_memory, library, task, context, claim. Every slot except task/claim is
filled by a registered section (core/payload/sections/), trimmed to its own
budget, and the whole payload is then squeezed under TOTAL_BUDGET characters,
task-specific context first. With a store, the result is cached in its meta
table per task, valid while (commit, task, board inputs) are unchanged.
"""

from __future__ import annotations

import hashlib
import json
import logging
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..contract import SCHEMA_VERSION, assert_valid, canonical_order
from .fit import fit, size
from .registry import TARGETS, Ctx, Section, script, sections

log = logging.getLogger("cauce.payload")

TOTAL_BUDGET = 8000          # chars of serialized JSON, the whole payload
DESCRIPTION_BUDGET = 1500    # task.description
CACHE_VERSION = "1"
CACHE_PREFIX = "payload_cache:"
# When over TOTAL_BUDGET, shrink these first (task-specific before the stable prefix).
SQUEEZE_ORDER = ("context.graph", "context.deps_handoffs", "context.task_memory",
                 "task.description", "library", "project_memory")
DEFAULTS: dict[str, Any] = {"project_memory": [], "library": [], "context.task_memory": [],
                            "context.deps_handoffs": [], "context.graph": None}


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _unique(values: Any) -> list[str]:
    out: list[str] = []
    for v in values or []:
        s = str(v)
        if s and s not in out:
            out.append(s)
    return out


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.isoformat(timespec="seconds")
    if value:
        text = str(value).strip().replace(" ", "T", 1)
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return _iso(dt)
        except ValueError:
            pass
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def head_commit(root: Path | None) -> str:
    """``git rev-parse HEAD`` in ``root``; "unknown" without a repo."""
    if root is None or not Path(root).is_dir():
        return "unknown"
    try:
        r = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True,
                           text=True, check=False, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else "unknown"


def _get(payload: dict, path: str) -> Any:
    node: Any = payload
    for part in path.split("."):
        node = node[part]
    return node


def _set(payload: dict, path: str, value: Any) -> None:
    *parents, last = path.split(".")
    node = payload
    for part in parents:
        node = node.setdefault(part, {})
    node[last] = value


# ---------------------------------------------------------------------------
# task + claim (not pluggable: they come straight from the board)
# ---------------------------------------------------------------------------

def task_part(task: dict[str, Any]) -> dict[str, Any]:
    tid = str(task["id"])
    scope = _unique(task.get("scope"))
    out: dict[str, Any] = {
        "id": tid,
        "title": str(task.get("title") or tid),
        "description": fit(str(task.get("description") or "").strip(), DESCRIPTION_BUDGET),
        "scope": scope,
        "depends_on": _unique(task.get("depends_on")),
        "test_paths": _unique(task.get("test_paths")),
        "suggested_model": None if task.get("suggested_model") is None else str(task["suggested_model"]),
        "permissions": {"write": list(scope), "network": bool(task.get("network", False))},
    }
    budget = task.get("budget")
    if isinstance(budget, dict):
        kept = {k: budget[k] for k in ("max_tokens", "max_minutes") if k in budget}
        if kept:
            out["budget"] = kept
    return out


def default_worktree(task_id: str) -> str:
    """claim_task.py's naming (internal mode): a sibling of the main checkout."""
    from ..store import main_checkout  # noqa: PLC0415
    return str(main_checkout().parent / f"task-{task_id}")


def claim_part(task: dict[str, Any], claim: dict[str, Any] | None) -> dict[str, Any]:
    claim = claim or {}
    tid = str(task["id"])
    owner = claim.get("owner") or task.get("owner")
    if not owner:
        raise ValueError(f"task {tid} has no owner: claim it first or pass claim={{'owner': ...}}")
    agent = claim.get("agent", task.get("agent")) or script("router").agent_of(str(owner))
    return {
        "owner": str(owner),
        "agent": None if agent is None else str(agent),
        "branch": f"task/{tid}",
        "worktree": str(claim.get("worktree") or task.get("worktree") or default_worktree(tid)),
        "claimed_at": _iso(claim.get("claimed_at") or task.get("claimed_at")),
    }


# ---------------------------------------------------------------------------
# cache (store meta table, one row per task)
# ---------------------------------------------------------------------------

def _fingerprint(ctx: Ctx, claim: dict[str, Any], secs: list[Section]) -> str:
    by_id = ctx.by_id
    memory = [{k: e.get(k) for k in ("id", "text", "paths", "kinds", "source")}
              for e in ctx.data.get("memory") or [] if isinstance(e, dict)]
    keys = []
    for s in secs:
        extra = None
        if s.cache_key is not None:
            try:
                extra = s.cache_key(ctx)
            except Exception:  # noqa: BLE001 - an unknown key just means "don't trust the cache"
                extra = datetime.now(timezone.utc).isoformat()
        keys.append([s.name, s.target, s.priority, s.budget, extra])
    blob = {"v": CACHE_VERSION, "task": ctx.task, "memory": memory, "claim": claim,
            "deps": [by_id.get(str(d)) for d in ctx.task.get("depends_on") or []],
            "root": str(ctx.root) if ctx.root else None, "sections": keys,
            "budgets": [TOTAL_BUDGET, DESCRIPTION_BUDGET]}
    return hashlib.sha256(json.dumps(blob, sort_keys=True, default=str).encode()).hexdigest()


def cached_payload(store: Any, task_id: str, commit: str, fingerprint: str) -> dict | None:
    raw = store.get_meta(CACHE_PREFIX + task_id)
    if not raw:
        return None
    try:
        entry = json.loads(raw)
    except ValueError:
        return None
    if entry.get("commit") != commit or entry.get("fingerprint") != fingerprint:
        return None
    return entry.get("payload")


def invalidate_cache(store: Any, task_id: str | None = None) -> None:
    """Drop the cached payload of one task, or of all of them."""
    with store.transaction() as c:
        if task_id is None:
            c.execute("DELETE FROM meta WHERE key LIKE ?", (CACHE_PREFIX + "%",))
        else:
            c.execute("DELETE FROM meta WHERE key=?", (CACHE_PREFIX + task_id,))


# ---------------------------------------------------------------------------
# the builder
# ---------------------------------------------------------------------------

def _run_sections(ctx: Ctx, secs: list[Section]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for target in TARGETS:
        for s in (s for s in secs if s.target == target):  # highest priority first
            try:
                value = s.build(ctx, s.budget)
            except Exception:  # noqa: BLE001 - one broken section must not break next_task
                log.exception("payload section %r failed; skipping it", s.name)
                continue
            if value is not None:
                values[target] = fit(value, s.budget)
                break
    return values


def _squeeze(payload: dict[str, Any]) -> None:
    for path in SQUEEZE_ORDER:
        over = size(payload) - TOTAL_BUDGET
        if over <= 0:
            return
        cur = _get(payload, path)
        if cur is None:
            continue
        _set(payload, path, fit(cur, max(size(cur) - over, 2)))


def build_task_payload(task: dict[str, Any] | str, data: dict[str, Any] | None = None, *,
                       store: Any = None, root: Path | str | None = None,
                       claim: dict[str, Any] | None = None, commit: str | None = None,
                       use_cache: bool = True) -> dict[str, Any]:
    """The validated next_task payload for ``task`` (a board dict or a task id).

    ``data``: parsed tasks.yaml (tasks + memory); defaults to the store's mirror
    and memory. ``root``: checkout to map (defaults to the claim's worktree when
    it exists). ``claim``: overrides for owner/agent/worktree/claimed_at.
    ``commit``: defaults to HEAD of ``root``. Raises ContractError if the result
    does not validate, ValueError if the task is unknown or unclaimed.
    """
    if data is None:
        data = ({"tasks": store.list_tasks(), "memory": store.list_memory()} if store is not None
                else {"tasks": [], "memory": []})
    if isinstance(task, str):
        tid = task
        task = next((t for t in data.get("tasks") or [] if str(t.get("id")) == tid), None)
        if task is None and store is not None:
            task = store.get_task(tid)
        if task is None:
            raise ValueError(f"unknown task {tid!r}")
    tid = str(task["id"])
    claim_out = claim_part(task, claim)
    if root is None and Path(claim_out["worktree"]).is_dir():
        root = claim_out["worktree"]
    root_path = Path(root) if root is not None else None
    ctx = Ctx(task=task, data=data, root=root_path, store=store,
              commit=commit or head_commit(root_path))
    secs = sections()

    fingerprint = None
    if store is not None and use_cache:
        fingerprint = _fingerprint(ctx, claim_out, secs)
        hit = cached_payload(store, tid, ctx.commit, fingerprint)
        if hit is not None:
            return hit

    values = _run_sections(ctx, secs)
    if "rules" not in values:
        raise ValueError("no payload section produced 'rules'")
    payload: dict[str, Any] = {"schema_version": SCHEMA_VERSION}
    for target in TARGETS:
        _set(payload, target, values.get(target, DEFAULTS.get(target)))
    payload["task"] = task_part(task)
    payload["claim"] = claim_out
    _squeeze(payload)
    payload = canonical_order(payload, "next_task")
    assert_valid(payload, "next_task")

    if fingerprint is not None:
        store.set_meta(CACHE_PREFIX + tid, json.dumps(
            {"commit": ctx.commit, "fingerprint": fingerprint, "payload": payload}, ensure_ascii=False))
    return payload


def payload_json(payload: dict[str, Any]) -> str:
    """Serialize in contract order (stable prefix first), as agents should receive it."""
    return json.dumps(canonical_order(payload, "next_task"), ensure_ascii=False, indent=1)
