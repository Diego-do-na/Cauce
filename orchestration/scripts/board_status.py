"""
board_status.py: `cauce status`. The board in one screen: progress, who is
working on what, what is ready (critical path first), and what each agent
enabled on this machine would take next.
"""

from __future__ import annotations

from datetime import datetime, timezone

from common import CauceError, SHARED, fail, load_tasks, sync_board
from local_config import enabled_agents
from router import agent_of, deps_done, effective_tier, load_profiles, rank_candidates, task_kind, unlock_counts


def _ago(iso: str | None) -> str:
    try:
        start = datetime.fromisoformat(str(iso))
    except (TypeError, ValueError):
        return "?"
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    m = (datetime.now(timezone.utc) - start).total_seconds() / 60
    return f"{m:.0f}m" if m < 60 else f"{m / 60:.1f}h"


def main() -> None:
    try:
        sync_board()
        data = load_tasks()
    except CauceError as exc:
        fail(str(exc))
        return
    tasks = data.get("tasks", [])
    by_id = {t["id"]: t for t in tasks}
    done = sum(1 for t in tasks if t.get("status") == "done")
    unlocks = unlock_counts(data)
    print(f"{done}/{len(tasks)} done" + ("  (team board)" if SHARED else "")
          + f"  |  memory: {len(data.get('memory') or [])} lessons")

    claimed = [t for t in tasks if t.get("status") == "claimed"]
    print(f"\nIn progress ({len(claimed)}):")
    for t in claimed:
        agent = t.get("agent") or agent_of(t.get("owner")) or "human"
        extra = f", attempt {int(t['attempts']) + 1}" if t.get("attempts") else ""
        print(f"  {t['id']:6s} {agent:13s} {_ago(t.get('claimed_at')):>6s}  {t.get('title', '')[:60]}{extra}")

    ready = [t for t in tasks if t.get("status") == "todo" and deps_done(t, by_id)]
    ready.sort(key=lambda t: -unlocks.get(t["id"], 0))
    print(f"\nReady ({len(ready)}):")
    for t in ready[:10]:
        print(f"  {t['id']:6s} {task_kind(t):9s} {effective_tier(t):8s} unlocks {unlocks.get(t['id'], 0):<3d} {t.get('title', '')[:55]}")
    blocked = sum(1 for t in tasks if t.get("status") == "todo") - len(ready)
    if blocked:
        print(f"  (+{blocked} waiting on dependencies)")

    profiles = load_profiles()
    agents = enabled_agents()
    if agents:
        print("\nNext pick per agent on this machine:")
        for a in agents:
            ranked, _ = rank_candidates(data, f"x-{a}", profiles)
            if ranked:
                e = ranked[0]
                print(f"  {a:13s} {e['task']['id']}  ({'; '.join(e['reasons'][:2]) or 'only option'})")
            else:
                print(f"  {a:13s} nothing to take")


if __name__ == "__main__":
    main()
