#!/usr/bin/env bash
# fleet.sh — run one autopilot.sh loop per agent CLI, in parallel, each
# claiming and finishing tasks independently against the same tasks.yaml.
# When one agent finishes its task before the other, it grabs the next
# eligible one right away instead of waiting on its sibling.
#
# This is safe by construction, not by luck: Cauce's scope-conflict check
# (on every claim) and its optimistic push-with-retry (on every tasks.yaml
# write) already handle concurrent claims correctly, whether from 2 agents
# on one machine or 3 people across 3 machines. What keeps it collision-free
# is tasks.yaml itself being designed with non-overlapping scopes /
# dependency chains — see AGENTS.md's Coordination rules section.
#
# Each agent gets its own Cauce "owner" identity (<owner>-<agent>) so the
# two loops each track their OWN in-flight claim and never mistake the
# other's claimed task for their own.
#
# Usage:
#   ./orchestration/scripts/fleet.sh                          # auto-detects claude/cursor-agent/muse/copilot/agy on PATH
#   ./orchestration/scripts/fleet.sh Diego                     # explicit base owner, auto-detect agents
#   ./orchestration/scripts/fleet.sh Diego claude cursor-agent # explicit owner + explicit agent list
#
# On macOS this opens one Terminal.app window per agent so each stays
# fully interactive (you still approve every action, same as running
# autopilot.sh by hand — nothing here bypasses permission prompts). On any
# other OS it just prints the exact commands for you to run yourself in
# separate terminals.
set -euo pipefail

BASE_OWNER="${1:-}"
if [ "$#" -gt 0 ]; then shift; fi
AGENTS=("$@")

# shellcheck disable=SC1091
source "$(dirname "${BASH_SOURCE[0]}")/_env.sh"   # sets MAIN_ROOT, CAUCE_HOME, CAUCE_EXTERNAL

if [ -z "$BASE_OWNER" ]; then
  BASE_OWNER="$(default_owner)"
fi
if [ -z "$BASE_OWNER" ]; then
  echo "error: no owner given and \`git config user.name\` is empty. Run ./orchestration/scripts/setup.sh first." >&2
  exit 1
fi

if [ "${#AGENTS[@]}" -eq 0 ]; then
  # The agents THIS machine runs: orchestration/local.yaml (`cauce init`),
  # else every supported CLI found on PATH. Not everyone has every agent.
  for candidate in $(enabled_agents); do
    AGENTS+=("$candidate")
  done
fi

if [ "${#AGENTS[@]}" -eq 0 ]; then
  echo "error: no agent enabled on this machine. Run 'cauce init' (or install claude / agy / copilot / cursor-agent)." >&2
  exit 1
fi

# Drop anything explicitly requested that isn't actually installed, rather
# than opening a terminal window that just fails.
CHECKED_AGENTS=()
for agent in "${AGENTS[@]}"; do
  if command -v "$agent" >/dev/null 2>&1; then
    CHECKED_AGENTS+=("$agent")
  else
    echo "warning: '$agent' not found on PATH, skipping it." >&2
  fi
done
AGENTS=("${CHECKED_AGENTS[@]}")

if [ "${#AGENTS[@]}" -eq 0 ]; then
  echo "error: none of the requested agents are installed." >&2
  exit 1
fi

# Refuse to start a fleet on a board that can never finish (cycles, broken
# depends_on, empty scopes). Warnings are printed but do not block.
if ! ( cd "$CAUCE_HOME" && { [ -d .venv ] && source .venv/bin/activate; true; } && python scripts/validate_board.py ); then
  echo "error: fix the board errors above before starting the fleet (or run autopilot.sh by hand)." >&2
  exit 1
fi
echo ""
( cd "$CAUCE_HOME" && { [ -d .venv ] && source .venv/bin/activate; true; } && python scripts/router.py preview --owner "$BASE_OWNER" --agents "${AGENTS[@]}" ) || true
echo ""

if [ "${#AGENTS[@]}" -eq 1 ]; then
  echo "Only one agent CLI available (${AGENTS[0]}) — running a single autopilot loop, nothing to parallelize."
  exec "$CAUCE_HOME/scripts/autopilot.sh" "${BASE_OWNER}-${AGENTS[0]}" "${AGENTS[0]}"
fi

echo "Starting one autopilot loop per agent: ${AGENTS[*]}"
echo "Each gets its own Cauce owner identity so they never confuse each other's claim:"
for agent in "${AGENTS[@]}"; do
  echo "  - ${BASE_OWNER}-${agent}  ->  $agent"
done
echo ""

# make_launcher AGENT -> path of a tiny script that runs that agent's autopilot
# (in external mode it carries CAUCE_TARGET_REPO along).
make_launcher() {
  local agent="$1" worker_owner="${BASE_OWNER}-$1" launcher target_export=""
  # No ".sh" suffix: BSD mktemp only randomizes a trailing run of X's.
  launcher="$(mktemp /tmp/cauce-fleet-XXXXXX)"
  if [ "$CAUCE_EXTERNAL" = "1" ]; then
    target_export="export CAUCE_TARGET_REPO=$(printf '%q' "$CAUCE_TARGET_REPO")"$'\n'
  fi
  cat > "$launcher" <<EOF
#!/usr/bin/env bash
cd "$MAIN_ROOT"
${target_export}exec "$CAUCE_HOME/scripts/autopilot.sh" "$worker_owner" "$agent"
EOF
  chmod +x "$launcher"
  echo "$launcher"
}

# Where the loops run: CAUCE_FLEET_MODE=tmux|terminal|print. Default:
# Terminal.app windows on macOS, a tmux session elsewhere when tmux exists.
MODE="${CAUCE_FLEET_MODE:-}"
if [ -z "$MODE" ]; then
  if [ "$(uname -s)" = "Darwin" ] && command -v osascript >/dev/null 2>&1; then MODE=terminal
  elif command -v tmux >/dev/null 2>&1; then MODE=tmux
  else MODE=print; fi
fi

if [ "$MODE" = "tmux" ]; then
  SESSION="cauce-$(basename "$MAIN_ROOT")"
  tmux has-session -t "$SESSION" 2>/dev/null && { echo "tmux session $SESSION already exists: tmux attach -t $SESSION"; exit 0; }
  FIRST=1
  for agent in "${AGENTS[@]}"; do
    L="$(make_launcher "$agent")"
    if [ "$FIRST" = "1" ]; then
      tmux new-session -d -s "$SESSION" -n "$agent" "$L"; FIRST=0
    else
      tmux new-window -t "$SESSION" -n "$agent" "$L"
    fi
    echo "tmux window '$agent' (owner ${BASE_OWNER}-${agent})"
  done
  echo ""
  echo "Attach with:  tmux attach -t $SESSION   (Ctrl+b n / p to move between agents)"
  [ -t 1 ] && [ -z "${TMUX:-}" ] && exec tmux attach -t "$SESSION"
  exit 0
fi

if [ "$MODE" = "terminal" ]; then
  for agent in "${AGENTS[@]}"; do
    WORKER_OWNER="${BASE_OWNER}-${agent}"
    LAUNCHER="$(make_launcher "$agent")"
    osascript -e "tell application \"Terminal\" to do script \"$LAUNCHER\"" >/dev/null
    echo "Opened a Terminal window for $agent (owner: $WORKER_OWNER)"
  done
  echo ""
  echo "Each window runs its own autopilot loop. Approve actions in each as usual;"
  echo "when a window's session ends, answer its [f]inish/[r]eopen/[q]uit prompt there."
else
  echo "No Terminal.app or tmux here: open one terminal per line below and run each yourself:"
  echo ""
  for agent in "${AGENTS[@]}"; do
    WORKER_OWNER="${BASE_OWNER}-${agent}"
    if [ "$CAUCE_EXTERNAL" = "1" ]; then
      echo "  CAUCE_TARGET_REPO=\"$CAUCE_TARGET_REPO\" \"$CAUCE_HOME/scripts/autopilot.sh\" \"$WORKER_OWNER\" \"$agent\""
    else
      echo "  cd \"$MAIN_ROOT\" && ./orchestration/scripts/autopilot.sh \"$WORKER_OWNER\" \"$agent\""
    fi
  done
fi
