"""``rules``: the short protocol. Identical bytes for every task and agent, so it
leads the payload and stays in the provider's prompt cache."""

from __future__ import annotations

from ..registry import Ctx, register

RULES = """Cauce protocol (contract 1.0). You are one of several coding agents working in parallel on the same repo, each in its own git worktree (claim.worktree) and branch (claim.branch). Cauce merges your branch when you call finish.
1. Write only inside task.permissions.write (= task.scope). If you truly need another path, stop and say so in finish (status blocked or needs_split with subtasks_proposed); do not edit it.
2. Build on what exists: read context.deps_handoffs and context.graph before exploring the repo; call existing functions instead of rewriting them.
3. Make small real commits on claim.branch. Never push or merge: finish does it. Never commit secrets or .env files.
4. Tests: run task.test_paths plus existing tests that cover modules you changed; never the whole suite. Report exactly what ran in finish.tests.
5. project_memory and context.task_memory are lessons earlier agents left: follow them.
6. Close with one finish call: status (done|failed|blocked|needs_split), summary, files_changed, tests, lessons (one line each, only what EVERY future agent on this project should know), usage."""


@register("rules", target="rules", budget=1400)
def build(ctx: Ctx, budget: int) -> str:
    return RULES
