"""next_task payload builder (contract 1.0).

    from core.payload import build_task_payload
    payload = build_task_payload(task_or_id, store=st, root=worktree)

Sections live in core/payload/sections/ and register themselves; add a file
there to add one (see registry.py). Import with orchestration/ on sys.path.
"""

from .builder import (CACHE_PREFIX, DESCRIPTION_BUDGET, TOTAL_BUDGET, build_task_payload, claim_part,
                      head_commit, invalidate_cache, payload_json, task_part)
from .fit import fit, size
from .registry import TARGETS, Ctx, Section, register, sections, unregister

__all__ = ["build_task_payload", "payload_json", "invalidate_cache", "task_part", "claim_part",
           "head_commit", "TOTAL_BUDGET", "DESCRIPTION_BUDGET", "CACHE_PREFIX", "TARGETS",
           "Ctx", "Section", "register", "unregister", "sections", "fit", "size"]
