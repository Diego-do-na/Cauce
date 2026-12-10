#!/usr/bin/env bash
# autopilot.sh — the loop: keep claiming the next eligible task, drop you
# into its worktree with the agent running interactively (normal
# permission prompts, exactly like running it by hand), and when the
# agent's session ends, STOP and ask YOU to confirm the work actually
# matches this task's declared scope before finishing it and moving on.
#
# This never bypasses permission prompts (no --dangerously-skip-permissions)
# and never marks a task done without your explicit confirmation here — the
# only thing automated is the claim -> launch -> (your review) -> finish ->
# claim-next cycle, so you only have to invoke this one script.
#
# If a task turns out to need work outside its declared scope, don't let
# the agent touch those files — say no when it asks, then either extend
# the task's Definition of Done to stay within its own files, or create a
# proper follow-up task with `add_task.py` (depends_on this one) instead.
# That's what keeps scopes non-overlapping across parallel claims.
#
# Which task: claim_task.py asks router.py (critical path, agent strengths,
# cost fit, history). Model, effort and the initial prompt come from
# agent_cmd.py (agents.yaml tiers, env pins, handoffs from dependencies,
# what the other agents are doing, failure output on retries). Rebuilt on
# every launch, so [e]scalate and failed finishes move up a tier.
#
# Before the finish/reopen/quit prompt, prints a deterministic summary of
# the session (task_log.py, no model call) so you don't have to scroll
# back through the whole conversation to decide.
#
# Usage:
#   ./orchestration/scripts/autopilot.sh                # owner = `git config user.name`, agent = claude
#   ./orchestration/scripts/autopilot.sh Paul            # explicit owner
#   ./orchestration/scripts/autopilot.sh Paul cursor-agent  # explicit owner + agent
set -euo pipefail

OWNER="${1:-}"
AGENT="${2:-claude}"

[ "$AGENT" = "cursor" ] && AGENT="cursor-agent"

# shellcheck disable=SC1091
source "$(dirname "${BASH_SOURCE[0]}")/_env.sh"   # sets MAIN_ROOT, CAUCE_HOME, CAUCE_EXTERNAL
export CAUCE_SCRIPTS_DIR="$CAUCE_HOME/scripts"  # python helpers below import from here, whatever the cwd
cd "$CAUCE_HOME"

if [ -d ".venv" ]; then
  # shellcheck disable=SC1091
  source .venv/bin/activate
fi

if [ -z "$OWNER" ]; then
  OWNER="$(default_owner)"
fi
if [ -z "$OWNER" ]; then
  echo "error: no owner given and \`git config user.name\` is empty. Run ./orchestration/scripts/setup.sh first, or pass a name: ./orchestration/scripts/autopilot.sh <name>" >&2
  exit 1
fi
# The router needs to know which agent this loop is: claim as <owner>-<agent>
# (fleet.sh already passes it that way).
case "$OWNER" in
  *-"$AGENT") ;;
  *) OWNER="${OWNER}-${AGENT}" ;;
esac

if ! command -v "$AGENT" >/dev/null 2>&1; then
  echo "error: '$AGENT' is not on PATH." >&2
  exit 1
fi

find_in_flight_claim() {
  # Prints two lines if found: the task id, then its suggested_model
  # (possibly empty) -- nothing at all if this owner has no claim.
  OWNER_ENV="$OWNER" python3 - <<'PY'
import os, sys
sys.path.insert(0, os.environ.get("CAUCE_SCRIPTS_DIR", "scripts"))
from common import load_tasks
owner = os.environ["OWNER_ENV"]
data = load_tasks()
for t in data.get("tasks", []):
    if t.get("status") == "claimed" and t.get("owner") == owner:
        print(t["id"])
        print(t.get("suggested_model") or "")
        break
PY
}

# sync_worktree_with_main WORKTREE -> rebases onto the latest origin/main
# right before every single launch (first claim, resume, AND reopen --
# "siempre, siempre"). finish_task.py now merges finished tasks straight
# into main, so any worktree that's been sitting a while needs this to
# actually see a dependency's code once it lands, not just its status in
# tasks.yaml. Non-overlapping scopes make a real conflict here unlikely;
# if one happens, this stops rather than launching on a half-rebased tree.
sync_worktree_with_main() {
  local worktree="$1"
  python scripts/locked_git.py -C "$worktree" fetch origin --quiet && python scripts/locked_git.py -C "$worktree" rebase origin/main --quiet
}

echo "Cauce autopilot started for '$OWNER' (agent: $AGENT)."
echo "Ctrl+C at any point leaves the current task exactly as it is."
echo ""

while true; do
  # External mode: the board is a local file and the target repo is the
  # user's own checkout -- nothing to pull (and pulling it would be invasive).
  if [ "$CAUCE_EXTERNAL" = "0" ] && ! python scripts/locked_git.py pull --quiet; then
    echo "warning: git pull failed, retrying in 10s..." >&2
    sleep 10
    continue
  fi

  IN_FLIGHT="$(find_in_flight_claim || true)"

  if [ -n "$IN_FLIGHT" ]; then
    TASK_ID="$(echo "$IN_FLIGHT" | sed -n '1p')"
    WORKTREE="$(TASK_ID_ENV="$TASK_ID" python3 -c 'import os, sys; sys.path.insert(0, os.environ.get("CAUCE_SCRIPTS_DIR", "scripts")); from common import task_worktree_path; print(task_worktree_path(os.environ["TASK_ID_ENV"]))')"
    echo "Resuming your already-claimed task $TASK_ID at $WORKTREE"
    RESUME_ARG="--resume"
  else
    echo "Looking for the next eligible task for '$OWNER'..."
    if ! OUTPUT="$(python scripts/claim_task.py --owner "$OWNER" 2>&1)"; then
      echo "Nothing claimable right now:"
      echo "$OUTPUT"
      echo "Retrying in 30s... (Ctrl+C to stop)"
      sleep 30
      continue
    fi
    echo "$OUTPUT"
    TASK_ID="$(echo "$OUTPUT" | sed -n 's/^Claimed \([A-Za-z0-9_-]*\):.*/\1/p')"
    RESUME_ARG=""
    WORKTREE="$(echo "$OUTPUT" | sed -n 's/^ *worktree: *//p')"
  fi

  if [ -z "$TASK_ID" ] || [ -z "$WORKTREE" ] || [ ! -d "$WORKTREE" ]; then
    echo "error: could not resolve a task id / worktree from claim_task.py's output, stopping." >&2
    exit 1
  fi

  # build_launch -> fills AGENT_ARGS (model, effort, flags, prompt with
  # handoffs and parallel work) from agent_cmd.py. Rebuilt before every
  # launch, so an [e]scalate or a failed finish picks a stronger tier and
  # the agent sees the failure output.
  build_launch() {
    AGENT_ARGS=()
    for _try in 1 2 3 4 5; do
      AGENT_ARGS=()
      while IFS= read -r -d '' a; do AGENT_ARGS+=("$a"); done \
        < <(python scripts/agent_cmd.py --agent "$AGENT" --task "$TASK_ID" $RESUME_ARG 2>"/tmp/cauce-cmd-$TASK_ID.err" || true)
      [ "${#AGENT_ARGS[@]}" -gt 0 ] && break
      sleep $((_try * 3))
    done
    if [ "${#AGENT_ARGS[@]}" -eq 0 ]; then
      echo "warning: could not build the launch command (see /tmp/cauce-cmd-$TASK_ID.err); the agent will open empty." >&2
      tail -5 "/tmp/cauce-cmd-$TASK_ID.err" >&2 || true
      AGENT_ARGS=("$AGENT")
      LAUNCH_SUMMARY="agent default"
    else
      LAUNCH_SUMMARY="$(tail -1 "/tmp/cauce-cmd-$TASK_ID.err" 2>/dev/null || true)"
    fi
  }

  while true; do
    echo ""
    echo "Syncing worktree with the latest main..."
    if ! sync_worktree_with_main "$WORKTREE"; then
      echo "error: could not rebase $WORKTREE onto origin/main (conflict?). Resolve by hand:" >&2
      echo "  cd $WORKTREE && git status" >&2
      echo "$TASK_ID stays claimed; re-run autopilot.sh once it's clean." >&2
      exit 1
    fi

    echo ""
    echo "=================================================================="
    build_launch
    echo " launching $AGENT in $WORKTREE"
    echo " $LAUNCH_SUMMARY"
    echo " Normal permission prompts apply. Approve/deny each action as usual."
    echo "=================================================================="
    echo ""

    ( prepare_agent_env "$AGENT"; cd "$WORKTREE" && "${AGENT_ARGS[@]}" ) || true   # agent's own exit code never stops the loop

    echo ""
    echo "------------------------------------------------------------------"
    echo " ${AGENT_ARGS[0]} session for $TASK_ID ended. Session summary:"
    echo ""
    python scripts/session.py summary "$TASK_ID" --after-session 2>&1 | sed 's/^/  /' || true
    echo ""
    echo " Before finishing: does the above stay inside this task's declared scope?"
    echo "   cd $WORKTREE && git status && git diff --stat"
    echo "------------------------------------------------------------------"
    echo " [f]inish & push   [r]eopen (same session)   [e]scalate (stronger model)"
    echo " [c]heckpoint & relay (fresh session from a summary, frees the context window)"
    echo " [l]et go (release to another agent)   [q]uit"
    read -r -p "> " CHOICE

    case "$CHOICE" in
      f|F)
        if python scripts/finish_task.py --task-id "$TASK_ID"; then
          echo "Finished $TASK_ID. Looking for the next task..."
        else
          echo "finish_task.py reported a problem (see above): $TASK_ID is left claimed, not finished."
          echo "The failure was recorded: the relaunch gets the failure output and a stronger tier."
          RESUME_ARG="--resume"
        fi
        break
        ;;
      r|R)
        RESUME_ARG="--resume"
        continue
        ;;
      e|E)
        python scripts/task_event.py escalate "$TASK_ID" || true
        RESUME_ARG="--resume"
        continue
        ;;
      c|C)
        if python scripts/session.py checkpoint "$TASK_ID"; then
          RESUME_ARG=""   # fresh session, seeded with the checkpoint
        fi
        continue
        ;;
      l|L)
        if python scripts/task_event.py release "$TASK_ID"; then
          echo "Released $TASK_ID (branch and worktree kept). Looking for the next task..."
          break
        fi
        ;;
      q|Q)
        echo "Stopping autopilot. $TASK_ID stays claimed — resume it later by re-running this script, or by cd-ing into $WORKTREE yourself."
        exit 0
        ;;
      *)
        echo "please answer f, r, e, c, l or q"
        ;;
    esac
  done
done
