#!/usr/bin/env bash
# work.sh — claim the next task the router picks for this agent and drop
# straight into its worktree running the agent CLI, in one command.
#
# Usage:
#   ./orchestration/scripts/work.sh                # owner = `git config user.name`, launches `claude`
#   ./orchestration/scripts/work.sh Paul           # explicit owner, launches `claude`
#   ./orchestration/scripts/work.sh Paul cursor-agent    # explicit owner, launches `cursor-agent` instead
#   ./orchestration/scripts/work.sh '' cursor-agent      # default owner, launches `cursor-agent`
#
# Which task: claim_task.py asks router.py (critical path, agent strengths,
# cost fit, history). Which model/effort and which prompt: agent_cmd.py
# (agents.yaml tier table, env pins, handoffs from dependencies and the
# list of what other agents are doing). Both are shared with autopilot.sh,
# so the two scripts can no longer drift apart.
#
# The agent stays fully interactive: every action still goes through its
# normal permission prompts.
set -euo pipefail

OWNER="${1:-}"
AGENT="${2:-claude}"
[ "$AGENT" = "cursor" ] && AGENT="cursor-agent"

# sync_worktree_with_main WORKTREE -> rebases that worktree's branch onto
# the latest origin/main before the agent starts, so a task always sees the
# code of the dependencies that finished before it.
sync_worktree_with_main() {
  local worktree="$1"
  python scripts/locked_git.py -C "$worktree" fetch origin --quiet && python scripts/locked_git.py -C "$worktree" rebase origin/main --quiet
}

# shellcheck disable=SC1091
source "$(dirname "${BASH_SOURCE[0]}")/_env.sh"   # sets MAIN_ROOT, CAUCE_HOME, CAUCE_EXTERNAL
export CAUCE_SCRIPTS_DIR="$CAUCE_HOME/scripts"
cd "$CAUCE_HOME"

if [ -d ".venv" ]; then
  # shellcheck disable=SC1091
  source .venv/bin/activate
fi

if [ -z "$OWNER" ]; then
  OWNER="$(git -C "$MAIN_ROOT" config user.name || true)"
fi
if [ -z "$OWNER" ]; then
  echo "error: no owner given and \`git config user.name\` is empty. Run ./orchestration/scripts/setup.sh first, or pass a name: ./orchestration/scripts/work.sh <name>" >&2
  exit 1
fi

# Claim as "<owner>-<agent>" so the router knows which agent it is picking
# for (a plain name stays a plain name when no agent suffix is wanted).
CLAIM_OWNER="$OWNER"
case "$OWNER" in
  *-"$AGENT") ;;
  *) CLAIM_OWNER="${OWNER}-${AGENT}" ;;
esac

if ! OUTPUT="$(python scripts/claim_task.py --owner "$CLAIM_OWNER" 2>&1)"; then
  echo "$OUTPUT" >&2
  exit 1
fi
echo "$OUTPUT"

WORKTREE="$(echo "$OUTPUT" | sed -n 's/^ *worktree: *//p')"
TASK_ID="$(echo "$OUTPUT" | sed -n 's/^Claimed \([A-Za-z0-9_-]*\):.*/\1/p')"
if [ -z "$WORKTREE" ] || [ ! -d "$WORKTREE" ]; then
  echo "error: could not find the worktree path in claim_task.py's output" >&2
  exit 1
fi

if ! command -v "$AGENT" >/dev/null 2>&1; then
  echo ""
  echo "warning: '$AGENT' is not on PATH. Claimed the task and created the worktree at:"
  echo "  $WORKTREE"
  echo "cd there and launch your agent manually."
  exit 0
fi

echo "Syncing worktree with the latest main..."
if ! sync_worktree_with_main "$WORKTREE"; then
  echo "error: could not rebase $WORKTREE onto origin/main (conflict?). Resolve by hand:" >&2
  echo "  cd $WORKTREE && git status" >&2
  echo "then launch the agent yourself once it's clean." >&2
  exit 1
fi

# Launch command (model, effort, flags, prompt), NUL separated.
# Retried: several fleet loops start at once and contend for the board.
AGENT_ARGS=()
for _try in 1 2 3 4 5; do
  AGENT_ARGS=()
  while IFS= read -r -d '' a; do AGENT_ARGS+=("$a"); done \
    < <(python scripts/agent_cmd.py --agent "$AGENT" --task "$TASK_ID" 2>"/tmp/cauce-cmd-$TASK_ID.err" || true)
  [ "${#AGENT_ARGS[@]}" -gt 0 ] && break
  sleep $((_try * 3))
done
if [ "${#AGENT_ARGS[@]}" -eq 0 ]; then
  echo "warning: could not build the launch command (see /tmp/cauce-cmd-$TASK_ID.err); the agent will open empty." >&2
  tail -5 "/tmp/cauce-cmd-$TASK_ID.err" >&2 || true
  AGENT_ARGS=("$AGENT")
fi

echo ""
echo "Launching $AGENT in $WORKTREE"
echo "  $(cat "/tmp/cauce-cmd-$TASK_ID.err" 2>/dev/null | tail -1)"
echo "Tip: when the session ends, run 'python orchestration/scripts/task_log.py $TASK_ID'"
echo "     then './orchestration/scripts/finish.sh $TASK_ID'."
prepare_agent_env "$AGENT"
cd "$WORKTREE"
exec "${AGENT_ARGS[@]}"
