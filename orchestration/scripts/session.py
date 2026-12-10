"""
session.py: everything about an agent's session on a task, for ANY agent.

    cauce summary T014      what happened: commits, files, scope check, handoff,
                            lessons, and (for Claude Code) tool calls and tokens
    cauce review T014       AI review of the diff against the task (helper agent)
    cauce checkpoint T014   save a checkpoint; the next launch starts a FRESH
                            session from it (frees a saturated context window)
    cauce tokens            token usage per task and per agent

The git based part works for every CLI (claude, agy, copilot, cursor-agent,
muse) because it reads the worktree, not the agent's logs. Claude Code
transcripts add tool calls and exact token counts on top.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from common import (
    CauceError,
    _default_base_branch,
    fail,
    find_task,
    load_tasks,
    now_iso,
    push_tasks_with_retry,
    run_git,
    task_worktree_path,
)
from prompt import HANDOFF_FILE
from router import agent_of, scopes_overlap

MAX_DIFF_CHARS = 14_000


# ---------------------------------------------------------------------------
# git facts (any agent)
# ---------------------------------------------------------------------------

def _base_ref() -> str:
    base = _default_base_branch()
    ref = f"origin/{base}"
    if run_git(["rev-parse", "--verify", "--quiet", ref], check=False).returncode != 0:
        ref = base
    return ref


def git_facts(task: dict[str, Any]) -> dict[str, Any]:
    """Commits, committed files and uncommitted files of the task's worktree."""
    wt = task_worktree_path(task["id"])
    branch = task.get("branch") or f"task/{task['id']}"
    facts: dict[str, Any] = {"worktree": str(wt), "exists": wt.is_dir(), "commits": [], "files": [],
                             "uncommitted": [], "diffstat": "", "base": ""}
    try:
        ref = _base_ref()
    except CauceError:
        return facts
    facts["base"] = ref
    log = run_git(["log", "--format=%h %s", "--no-merges", f"{ref}..{branch}"], check=False)
    facts["commits"] = [c for c in log.stdout.splitlines() if c.strip()]
    facts["files"] = run_git(["diff", "--name-only", f"{ref}...{branch}"], check=False).stdout.split()
    facts["diffstat"] = run_git(["diff", "--shortstat", f"{ref}...{branch}"], check=False).stdout.strip()
    if wt.is_dir():
        st = run_git(["-C", str(wt), "status", "--porcelain"], check=False).stdout
        facts["uncommitted"] = [line[3:] for line in st.splitlines() if line.strip() and not line.endswith(HANDOFF_FILE)]
    return facts


def outside_scope(files: list[str], scope: list[str]) -> list[str]:
    """Files that are not inside any scope entry. Lockfiles and the handoff
    note are ignored: agents legitimately touch them."""
    ignore = {HANDOFF_FILE, "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "poetry.lock", "uv.lock",
              "Cargo.lock", "go.sum"}
    return [f for f in files if f.split("/")[-1] not in ignore and not scopes_overlap([f], scope or [])]


def read_handoff(task: dict[str, Any]) -> str:
    p = task_worktree_path(task["id"]) / HANDOFF_FILE
    try:
        return p.read_text(encoding="utf-8", errors="replace").strip() if p.exists() else ""
    except OSError:
        return ""


# ---------------------------------------------------------------------------
# Claude Code transcripts: tool calls and tokens
# ---------------------------------------------------------------------------

def _claude_dir(worktree: Path) -> Path:
    return Path.home() / ".claude" / "projects" / str(worktree.resolve()).replace("/", "-")


def claude_usage(task: dict[str, Any]) -> dict[str, int] | None:
    """Sum of token usage over every Claude Code transcript of this task's
    worktree. None when there is no transcript (other agents)."""
    d = _claude_dir(task_worktree_path(task["id"]))
    files = sorted(d.glob("*.jsonl")) if d.is_dir() else []
    if not files:
        return None
    total = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "sessions": len(files)}
    seen: set[str] = set()
    for f in files:
        try:
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            msg = e.get("message") or {}
            usage = msg.get("usage") if isinstance(msg, dict) else None
            if e.get("type") != "assistant" or not usage:
                continue
            mid = msg.get("id") or e.get("uuid") or ""
            if mid in seen:  # one API message can be split over several lines
                continue
            seen.add(mid)
            total["input"] += int(usage.get("input_tokens") or 0)
            total["output"] += int(usage.get("output_tokens") or 0)
            total["cache_read"] += int(usage.get("cache_read_input_tokens") or 0)
            total["cache_write"] += int(usage.get("cache_creation_input_tokens") or 0)
    return total


def _transcript_summary(task: dict[str, Any]) -> dict[str, Any] | None:
    try:
        from task_log import _most_recent_transcript, summarize_transcript  # noqa: PLC0415
    except ImportError:
        return None
    t = _most_recent_transcript(_claude_dir(task_worktree_path(task["id"])))
    return summarize_transcript(t) if t else None


# ---------------------------------------------------------------------------
# summary
# ---------------------------------------------------------------------------

def summary_text(task: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    facts = git_facts(task)
    agent = task.get("agent") or agent_of(task.get("owner")) or "human"
    lines = [f"{task['id']}: {task.get('title', '')}  ({agent}, {task.get('status')})"]
    lines.append(f"commits: {len(facts['commits'])}  {facts['diffstat']}")
    for c in facts["commits"][:8]:
        lines.append(f"    {c}")
    if facts["uncommitted"]:
        lines.append(f"UNCOMMITTED changes ({len(facts['uncommitted'])}): {', '.join(facts['uncommitted'][:10])}"
                     "  -> finish only merges committed work")
    out = outside_scope(sorted(set(facts["files"]) | set(facts["uncommitted"])), task.get("scope") or [])
    if out:
        lines.append(f"OUTSIDE SCOPE ({len(out)}): {', '.join(out[:12])}")
    else:
        lines.append("scope: every changed file is inside the task's scope")
    notes = read_handoff(task)
    if notes:
        from memory import extract_lessons  # noqa: PLC0415
        lessons = extract_lessons(notes)
        lines.append(f"handoff: {HANDOFF_FILE} written ({len(notes)} chars, {len(lessons)} lessons)")
    else:
        lines.append(f"handoff: {HANDOFF_FILE} MISSING (ask the agent to write it before finishing)")
    tr = _transcript_summary(task)
    if tr:
        lines.append(f"claude session: {len(tr['tool_calls'])} tool calls, {tr['start']} to {tr['end']}")
        if tr.get("away_summary"):
            lines.append(f"    {tr['away_summary']}")
    usage = claude_usage(task)
    if usage:
        lines.append(f"tokens: in {usage['input']:,}  out {usage['output']:,}  cache read {usage['cache_read']:,}"
                     f"  cache write {usage['cache_write']:,}  ({usage['sessions']} sessions)")
    return "\n".join(lines), {"facts": facts, "outside": out, "notes": notes}


# ---------------------------------------------------------------------------
# review (helper agent)
# ---------------------------------------------------------------------------

def review(task: dict[str, Any]) -> str | None:
    from headless import run_headless  # noqa: PLC0415
    facts = git_facts(task)
    ref = facts["base"] or "main"
    branch = task.get("branch") or f"task/{task['id']}"
    diff = run_git(["diff", f"{ref}...{branch}"], check=False).stdout
    if not diff.strip():
        return "VERDICT: NOTHING TO REVIEW\nNo committed changes on this branch yet."
    out = outside_scope(facts["files"], task.get("scope") or [])
    prompt = (
        "You review a coding agent's work for a task. Reply in at most 10 short lines. "
        "First line exactly 'VERDICT: OK' or 'VERDICT: ISSUES'. Then the concrete problems only "
        "(missing requirement, obvious bug, broken contract, test that cannot pass, secrets committed). "
        "No style nitpicks, no praise.\n\n"
        f"TASK {task['id']}: {task.get('title', '')}\n{task.get('description', '')}\n"
        f"SCOPE: {', '.join(task.get('scope') or [])}\n"
        f"DECLARED TESTS: {', '.join(task.get('test_paths') or []) or 'none'}\n"
        f"FILES OUTSIDE SCOPE: {', '.join(out) or 'none'}\n\nDIFF:\n{diff[:MAX_DIFF_CHARS]}"
        + ("\n... (diff truncated)" if len(diff) > MAX_DIFF_CHARS else "")
    )
    return run_headless(prompt)


# ---------------------------------------------------------------------------
# checkpoint / relay
# ---------------------------------------------------------------------------

def build_checkpoint(task: dict[str, Any]) -> str:
    facts = git_facts(task)
    notes = read_handoff(task)
    det = [f"Commits so far: " + ("; ".join(facts["commits"][:12]) or "none"),
           f"Files changed: " + (", ".join(facts["files"][:25]) or "none")]
    if facts["uncommitted"]:
        det.append("Uncommitted (still in the worktree): " + ", ".join(facts["uncommitted"][:15]))
    if notes:
        det.append("Handoff notes so far:\n" + notes[:1500])
    tr = _transcript_summary(task)
    if tr and tr.get("tool_calls"):
        det.append("Last actions: " + " | ".join(tr["tool_calls"][-12:]))
    deterministic = "\n".join(det)
    from headless import run_headless  # noqa: PLC0415
    ai = run_headless(
        "Write a checkpoint so a NEW coding agent session can continue this task without the old "
        "conversation. At most 15 lines: what is done, what is left (concrete), next step, traps found. "
        f"No preamble.\n\nTASK {task['id']}: {task.get('title', '')}\n{task.get('description', '')}\n\n"
        f"{deterministic}"
    )
    return (ai + "\n\n" + deterministic) if ai else deterministic


def save_checkpoint(task_id: str, text: str) -> None:
    def mutate(data: dict[str, Any]) -> dict[str, Any]:
        t = find_task(data, task_id)
        if t is None:
            raise CauceError(f"no task {task_id!r}")
        t["checkpoint"] = {"text": text[:6000], "at": now_iso()}
        return data
    push_tasks_with_retry(mutate, commit_message=f"chore(tasks): checkpoint {task_id}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _tokens_table(data: dict[str, Any]) -> None:
    rows, per_agent = [], {}
    for t in data.get("tasks", []):
        tok = t.get("tokens")
        if not tok:
            continue
        total = int(tok.get("input", 0)) + int(tok.get("output", 0))
        agent = t.get("agent") or agent_of(t.get("owner")) or "human"
        rows.append((t["id"], agent, tok))
        a = per_agent.setdefault(agent, {"tasks": 0, "in": 0, "out": 0, "cache_read": 0})
        a["tasks"] += 1
        a["in"] += int(tok.get("input", 0))
        a["out"] += int(tok.get("output", 0))
        a["cache_read"] += int(tok.get("cache_read", 0))
    if not rows:
        print("no token data yet (recorded at finish for Claude Code sessions)")
        return
    for tid, agent, tok in rows:
        print(f"{tid:6s} {agent:13s} in {tok.get('input', 0):>10,}  out {tok.get('output', 0):>9,}  "
              f"cache read {tok.get('cache_read', 0):>11,}")
    print("")
    for agent, a in per_agent.items():
        hit = a["cache_read"] / max(1, a["cache_read"] + a["in"])
        print(f"{agent:13s} {a['tasks']} tasks  in {a['in']:,}  out {a['out']:,}  cache hit {hit:.0%}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect an agent's session on a task.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("summary")
    s.add_argument("task_id")
    s.add_argument("--after-session", action="store_true", help="also run the auto review if enabled")
    r = sub.add_parser("review")
    r.add_argument("task_id")
    c = sub.add_parser("checkpoint")
    c.add_argument("task_id")
    sub.add_parser("tokens")
    args = parser.parse_args()
    try:
        data = load_tasks()
        if args.cmd == "tokens":
            _tokens_table(data)
            return
        task = find_task(data, args.task_id)
        if task is None:
            raise CauceError(f"no task {args.task_id!r}")
        if args.cmd == "summary":
            text, _ = summary_text(task)
            print(text)
            from local_config import load_local  # noqa: PLC0415
            if args.after_session and load_local().get("review") and os.environ.get("CAUCE_NO_REVIEW") != "1":
                print("\nreview (helper agent):")
                verdict = review(task)
                print(verdict or "  (no helper agent available, skipped)")
        elif args.cmd == "review":
            verdict = review(task)
            print(verdict or "no helper agent available (cauce init to pick one)")
        else:
            text = build_checkpoint(task)
            save_checkpoint(task["id"], text)
            print(f"checkpoint saved for {task['id']} ({len(text)} chars); the next launch starts a fresh "
                  f"session from it instead of the old conversation")
    except CauceError as exc:
        fail(str(exc))


if __name__ == "__main__":
    main()
