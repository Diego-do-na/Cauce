"""
boss-dashboard — read-only monitor.

This app never writes to git or tasks.yaml. It keeps its own local
"mirror" clone (separate from anyone's working checkout) so that
watching the board never interferes with someone's in-progress work, and
so it's safe to leave running unattended.

Run:
    uvicorn app:app --port 8000 --app-dir orchestration/boss-dashboard
(or `cd orchestration/boss-dashboard && uvicorn app:app --port 8000`,
or just `./orchestration/scripts/dashboard.sh` from the repo root)

Config (env vars, both optional):
    CAUCE_REPO_URL    where to clone the mirror from. Defaults to the git
                       repository this file lives inside (the whole
                       product repo, found by walking up from
                       orchestration/boss-dashboard/), which is enough for
                       one person watching their own team's local remote
                       setup; point it at the real GitHub URL for a
                       dashboard that runs somewhere else.
    CAUCE_MIRROR_PATH where to keep the mirror clone. Defaults to
                       orchestration/boss-dashboard/_mirror (gitignored).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

APP_DIR = Path(__file__).resolve().parent
ORCH_ROOT = APP_DIR.parent          # .../orchestration
GIT_ROOT = ORCH_ROOT.parent         # the actual product repo root
sys.path.insert(0, str(ORCH_ROOT / "scripts"))

from common import (  # noqa: E402
    SHARED,
    sync_board,
    EXTERNAL,
    REPO_ROOT,
    CauceError,
    dependencies_satisfied,
    load_tasks,
    read_dotenv,
    tasks_by_id,
)
import router  # noqa: E402

MIRROR_PATH = Path(os.environ.get("CAUCE_MIRROR_PATH", APP_DIR / "_mirror")).resolve()
# Default clones the whole repo (GIT_ROOT), not just orchestration/ — the
# mirror needs api/, ml/, console/ etc. too so `git log`/branch activity
# for task branches (which touch product code) is meaningful, and because
# orchestration/ alone isn't a git repository to clone from.
REPO_URL = os.environ.get("CAUCE_REPO_URL", str(GIT_ROOT))

# Where the read-only `git log` calls run. Internal mode: the private mirror
# clone (so watching never touches anyone's working checkout). External
# target mode: the target repo itself -- `git log` only reads, and it makes
# the view live (no fetch lag), including unpushed local task branches.
GIT_CWD = REPO_ROOT if EXTERNAL else MIRROR_PATH

app = FastAPI(title="Cauce Boss Dashboard")


def _run_git(args: list[str], cwd: Path, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout)


def _ensure_mirror() -> None:
    """Clone the mirror once if it doesn't exist yet. Never raises past
    here — a broken mirror should surface as a clean JSON error, not a 500
    with a traceback."""
    if (MIRROR_PATH / ".git").exists():
        return
    MIRROR_PATH.parent.mkdir(parents=True, exist_ok=True)
    result = _run_git(["clone", "--quiet", REPO_URL, str(MIRROR_PATH)], cwd=MIRROR_PATH.parent)
    if result.returncode != 0:
        raise CauceError(f"could not clone mirror from {REPO_URL!r}: {result.stderr.strip()}")


def _default_base_branch() -> str:
    """Prefer 'main', fall back to 'master' — don't trust the mirror's
    local HEAD symref, which can go stale (e.g. if the remote's default
    branch changed after the mirror was first cloned)."""
    for candidate in ("main", "master"):
        exists = _run_git(["rev-parse", "--verify", f"origin/{candidate}"], cwd=MIRROR_PATH)
        if exists.returncode == 0:
            return candidate
    raise CauceError("could not find an origin/main or origin/master branch in the mirror")


def _refresh_mirror() -> None:
    _ensure_mirror()
    # Pull in every branch ref, so we can report "last commit" per task
    # branch as well as read tasks.yaml off the base branch.
    fetch = _run_git(["fetch", "--quiet", "origin", "+refs/heads/*:refs/remotes/origin/*"], cwd=MIRROR_PATH)
    if fetch.returncode != 0:
        raise CauceError(f"mirror `git fetch` failed: {fetch.stderr.strip()}")
    base = _default_base_branch()
    # Hard-reset onto origin/<base> instead of `git pull`: robust even if
    # the mirror's checked-out branch or tracking info doesn't match the
    # remote's current default (this is a read-only mirror, so discarding
    # any local state here is always safe).
    checkout = _run_git(["checkout", "--quiet", "-B", base, f"origin/{base}"], cwd=MIRROR_PATH)
    if checkout.returncode != 0:
        raise CauceError(f"mirror checkout of {base!r} failed: {checkout.stderr.strip()}")


def _last_commit_relative(branch: str) -> str | None:
    for ref in (f"origin/{branch}", branch):
        result = _run_git(["log", "-1", "--format=%cr", ref], cwd=GIT_CWD)
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    return None


def _last_own_commit(branch: str) -> str | None:
    """Relative time of the newest commit that is on `branch` but not on the
    base branch: "no commits yet" really means the agent has not committed,
    instead of echoing main's last commit."""
    for base in ("origin/main", "main", "origin/master", "master"):
        if _run_git(["rev-parse", "--verify", "--quiet", base], cwd=GIT_CWD).returncode != 0:
            continue
        for ref in (f"origin/{branch}", branch):
            result = _run_git(["log", "-1", "--format=%cr", f"{base}..{ref}"], cwd=GIT_CWD)
            if result.returncode == 0:
                return result.stdout.strip() or None
        return None
    return _last_commit_relative(branch)


def _recent_commits(branch: str, limit: int = 5) -> list[dict[str, str]]:
    for ref in (f"origin/{branch}", branch):
        result = _run_git(
            ["log", f"-{limit}", "--format=%h|%cr|%s", ref],
            cwd=GIT_CWD,
        )
        if result.returncode == 0 and result.stdout.strip():
            commits = []
            for line in result.stdout.strip().splitlines():
                parts = line.split("|", 2)
                if len(parts) == 3:
                    commits.append({"hash": parts[0], "when": parts[1], "message": parts[2]})
            return commits
    return []


_last_sync = 0.0


def _live_tokens(task: dict[str, Any]) -> int | None:
    """Tokens spent so far on a claimed task (Claude Code transcripts only)."""
    try:
        from session import claude_usage  # noqa: PLC0415
        u = claude_usage(task)
    except Exception:  # noqa: BLE001
        return None
    return (u["input"] + u["output"]) if u else None


def _sync_shared() -> None:
    global _last_sync
    import time
    if time.monotonic() - _last_sync < 4:
        return
    _last_sync = time.monotonic()
    try:
        sync_board()
    except CauceError:
        pass  # show the last known board rather than an error page


def _minutes_since(iso: Any) -> float | None:
    from datetime import datetime, timezone
    try:
        start = datetime.fromisoformat(str(iso))
    except (TypeError, ValueError):
        return None
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    return round((datetime.now(timezone.utc) - start).total_seconds() / 60, 1)


def _insights(data: dict[str, Any]) -> dict[str, Any]:
    """Everything the v2 UI shows beyond the raw columns: agent lanes, the
    router's next pick per agent, and simple throughput stats. Pure reads."""
    import shutil

    tasks: list[dict[str, Any]] = data.get("tasks", [])
    by_id = tasks_by_id(data)
    profiles = router.load_profiles()
    dotenv = read_dotenv()
    unlocks = router.unlock_counts(data)

    lanes = []
    for t in tasks:
        if t.get("status") != "claimed":
            continue
        agent = t.get("agent") or router.agent_of(t.get("owner")) or "human"
        settings = router.launch_settings(agent, t, profiles, dotenv) if agent != "human" else {}
        branch = t.get("branch")
        lanes.append({
            "id": t["id"],
            "title": t.get("title"),
            "owner": t.get("owner"),
            "agent": agent,
            "tier": router.effective_tier(t),
            "kind": router.task_kind(t),
            "model": settings.get("model") or "",
            "effort": settings.get("effort") or "",
            "elapsed_min": _minutes_since(t.get("claimed_at")),
            "last_commit": _last_own_commit(branch) if branch else None,
            "attempts": int(t.get("attempts") or 0),
            "scope": t.get("scope") or [],
            "unlocks": unlocks.get(t["id"], 0),
            "tokens": _live_tokens(t),
        })

    from local_config import enabled_agents  # noqa: PLC0415
    installed = [a for a in profiles["agents"] if shutil.which(a)]
    agents = enabled_agents() or installed or list(profiles["agents"])
    busy = {lane["agent"] for lane in lanes}
    next_up = []
    for agent in agents:
        ranked, blocked = router.rank_candidates(data, f"preview-{agent}", profiles)
        entry: dict[str, Any] = {"agent": agent, "busy": agent in busy, "installed": agent in installed}
        if ranked:
            best = ranked[0]
            s = router.launch_settings(agent, best["task"], profiles, dotenv)
            entry.update({
                "task_id": best["task"]["id"],
                "title": best["task"].get("title"),
                "score": best["score"],
                "reasons": best["reasons"],
                "tier": best["tier"],
                "kind": best["kind"],
                "model": s["model"],
                "effort": s["effort"],
            })
        else:
            entry["blocked"] = blocked[:4]
        next_up.append(entry)

    done = [t for t in tasks if t.get("status") == "done"]
    durations = [d for d in (router._minutes(t) for t in done) if d]
    per_agent: dict[str, dict[str, Any]] = {}
    for t in done:
        agent = t.get("agent") or router.agent_of(t.get("owner")) or "human"
        row = per_agent.setdefault(agent, {"agent": agent, "done": 0, "minutes": [], "tokens": 0, "cache_read": 0})
        row["done"] += 1
        tok = t.get("tokens") or {}
        row["tokens"] += int(tok.get("input", 0)) + int(tok.get("output", 0))
        row["cache_read"] += int(tok.get("cache_read", 0))
        mins = router._minutes(t)
        if mins:
            row["minutes"].append(mins)
    agent_stats = []
    for row in per_agent.values():
        mins = row.pop("minutes")
        row["avg_min"] = round(sum(mins) / len(mins), 1) if mins else None
        agent_stats.append(row)
    agent_stats.sort(key=lambda r: -r["done"])

    recent = [t for t in done if (_minutes_since(t.get("done_at")) or 1e9) <= 60]
    ready = [t for t in tasks if t.get("status") == "todo" and dependencies_satisfied(t, by_id)]
    return {
        "lanes": lanes,
        "next_up": next_up,
        "router_mode": router.router_mode(),
        "stats": {
            "ready": len(ready),
            "blocked": sum(1 for t in tasks if t.get("status") == "todo") - len(ready),
            "in_progress": len(lanes),
            "done_last_hour": len(recent),
            "avg_task_min": round(sum(durations) / len(durations), 1) if durations else None,
            "failed_attempts": sum(int(t.get("attempts") or 0) for t in tasks),
            "per_agent": agent_stats,
        },
    }


@app.get("/api/state")
def get_state() -> JSONResponse:
    try:
        if EXTERNAL:
            if SHARED:
                _sync_shared()  # team board: pull the cauce/board branch (throttled)
            data = load_tasks()  # the local board file, re-read on every poll
        else:
            _refresh_mirror()
            data = load_tasks(MIRROR_PATH / "orchestration" / "tasks.yaml")
    except CauceError as exc:
        # A monitor that can't reach git should say so plainly, not crash.
        return JSONResponse(status_code=503, content={"error": str(exc)})

    tasks: list[dict[str, Any]] = data.get("tasks", [])
    by_id = tasks_by_id(data)
    unlocks = router.unlock_counts(data)
    total = len(tasks)
    done_count = sum(1 for t in tasks if t.get("status") == "done")
    percent_complete = round((done_count / total) * 100, 1) if total else 0.0

    columns: dict[str, list[dict[str, Any]]] = {"todo": [], "claimed": [], "done": []}
    activity: list[dict[str, Any]] = []

    for task in tasks:
        status = task.get("status", "todo")
        entry = dict(task)
        entry["ready"] = status == "todo" and dependencies_satisfied(task, by_id)
        entry["kind"] = router.task_kind(task)
        entry["tier"] = router.effective_tier(task)
        entry["unlocks"] = unlocks.get(task["id"], 0)
        entry["waiting_on"] = [d for d in task.get("depends_on") or [] if (by_id.get(d) or {}).get("status") != "done"]
        columns.setdefault(status, []).append(entry)

        branch = task.get("branch")
        if branch and status == "claimed":
            activity.append(
                {
                    "task_id": task["id"],
                    "title": task["title"],
                    "owner": task.get("owner"),
                    "branch": branch,
                    "status": status,
                    "last_commit": _last_own_commit(branch),
                    "recent_commits": _recent_commits(branch),
                }
            )

    try:
        insights = _insights(data)
    except Exception as exc:  # noqa: BLE001 - the board must render even if insights break
        insights = {"insights_error": str(exc)}

    return JSONResponse(
        {
            "target": REPO_ROOT.name if EXTERNAL else None,
            "shared_board": SHARED,
            "percent_complete": percent_complete,
            "total": total,
            "done_count": done_count,
            "columns": columns,
            "activity": activity,
            **insights,
        }
    )


@app.get("/api/task/{task_id}")
def get_task(task_id: str) -> JSONResponse:
    """Full detail for the side panel: the task, its handoff, recent commits
    on its branch, and the exact prompt an agent would get right now."""
    from prompt import build_prompt  # noqa: PLC0415

    try:
        data = load_tasks() if EXTERNAL else load_tasks(MIRROR_PATH / "orchestration" / "tasks.yaml")
    except CauceError as exc:
        return JSONResponse(status_code=503, content={"error": str(exc)})
    by_id = tasks_by_id(data)
    task = by_id.get(task_id)
    if task is None:
        return JSONResponse(status_code=404, content={"error": f"no task {task_id}"})
    branch = task.get("branch")
    return JSONResponse({
        "task": task,
        "kind": router.task_kind(task),
        "tier": router.effective_tier(task),
        "base_tier": router.base_tier(task),
        "unlocks": router.unlock_counts(data).get(task_id, 0),
        "dependents": [t["id"] for t in data.get("tasks", []) if task_id in (t.get("depends_on") or [])],
        "commits": _recent_commits(branch, limit=8) if branch and task.get("status") != "done" else [],
        "prompt": build_prompt(task, data) if task.get("status") != "done" else "",
    })


@app.get("/api/actions")
def actions_enabled() -> JSONResponse:
    return JSONResponse({"enabled": bool(os.environ.get("CAUCE_DASHBOARD_TOKEN", "").strip())})


@app.post("/api/action")
async def do_action(request: Request) -> JSONResponse:
    """Write actions from the dashboard: release / escalate / note / remember /
    checkpoint. Off unless CAUCE_DASHBOARD_TOKEN is set (orchestration/.env);
    every request must carry it in X-Cauce-Token. Same code paths as the CLI."""
    import hmac

    expected = os.environ.get("CAUCE_DASHBOARD_TOKEN", "").strip()
    if not expected:
        return JSONResponse(status_code=403, content={"error": "actions are off: set CAUCE_DASHBOARD_TOKEN in orchestration/.env"})
    if not hmac.compare_digest(request.headers.get("x-cauce-token", ""), expected):
        return JSONResponse(status_code=401, content={"error": "wrong token"})
    body = await request.json()
    action = body.get("action")
    task_id = str(body.get("task_id") or "")
    text = str(body.get("text") or "").strip()
    try:
        from common import assert_main_checkout, now_iso, push_tasks_with_retry  # noqa: PLC0415
        import task_event  # noqa: PLC0415
        assert_main_checkout()
        if action == "release":
            task_event.release(task_id)
        elif action == "escalate":
            task_event.record_failure(task_id, text or "escalated from the dashboard")
        elif action == "note":
            if not text:
                raise CauceError("note text is empty")
            task_event.add_note(task_id, text)
        elif action == "remember":
            if not text:
                raise CauceError("memory text is empty")
            from memory import add_entry  # noqa: PLC0415
            push_tasks_with_retry(lambda d: (add_entry(d, text, [], [], "human", now_iso()), d)[1],
                                  commit_message="chore(memory): remember (dashboard)")
        elif action == "checkpoint":
            import session  # noqa: PLC0415
            data = load_tasks()
            task = next((t for t in data.get("tasks", []) if t.get("id") == task_id), None)
            if task is None:
                raise CauceError(f"no task {task_id}")
            session.save_checkpoint(task_id, session.build_checkpoint(task))
        else:
            raise CauceError(f"unknown action {action!r}")
    except CauceError as exc:
        return JSONResponse(status_code=400, content={"error": str(exc)})
    global _last_sync
    _last_sync = 0.0
    return JSONResponse({"ok": True})


@app.get("/")
def index() -> FileResponse:
    return FileResponse(APP_DIR / "static" / "index.html")


app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")
