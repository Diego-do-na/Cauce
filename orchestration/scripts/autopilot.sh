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
# Model selection: the claimed task's suggested_model (from tasks.yaml) is
# passed to the agent via --model, resolved per-agent by
# resolve_model_flag() below -- see its comment for what's verified vs. not.
#
# Initial prompt: the claimed task's title+description is passed as the
# agent's initial prompt (a trailing positional argument -- confirmed this
# keeps the session fully interactive and still gates every action on a
# real permission prompt, it's just no longer sitting at an empty input
# box). Re-sent on [r]eopen too, since each reopened session starts fresh
# with no memory of the earlier one.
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

# See work.sh for the full rationale of this mapping (kept in sync there).
CAUCE_CURSOR_CHEAP_MODEL="${CAUCE_CURSOR_CHEAP_MODEL:-}"  # env, else orchestration/.env, else gpt-5-mini

resolve_model_flag() {
  local agent="$1" suggested="$2"
  case "$agent" in
    claude)
      echo "${suggested:-haiku}"
      ;;
    cursor-agent|cursor)
      local m="${CAUCE_CURSOR_CHEAP_MODEL:-$(dotenv_get CAUCE_CURSOR_CHEAP_MODEL)}"
      echo "${m:-gpt-5-mini}"
      ;;
    muse)
      # Muse Code has its own model catalog: never forward Claude-style
      # names. Empty = no --model flag = Muse Code's default model.
      echo "${CAUCE_MUSE_MODEL:-$(dotenv_get CAUCE_MUSE_MODEL)}"
      ;;
    copilot)
      # GitHub Copilot CLI (`copilot [OPTIONS]`, --model <id>, -i <prompt>).
      # Own model catalog: Claude-style names are never forwarded. Empty (the
      # default) = no --model flag = Copilot's own default; set
      # CAUCE_COPILOT_MODEL (env or orchestration/.env) to pin one ('auto' lets
      # Copilot pick).
      echo "${CAUCE_COPILOT_MODEL:-$(dotenv_get CAUCE_COPILOT_MODEL)}"
      ;;
    agy)
      # Google Antigravity CLI (`agy [OPTIONS]`, --model, --effort, -i <prompt>).
      # Own model catalog (`agy models` lists it): Claude-style names are never
      # forwarded. Empty (the default) = no --model flag = Antigravity's own
      # default; set CAUCE_AGY_MODEL (env or orchestration/.env) to pin one.
      # Without a pin, map the task's suggested tier to Antigravity's Claude
      # bucket (separate quota from Gemini): opus -> claude-opus-5-5-high,
      # sonnet -> claude-sonnet-5-5-high; anything else -> Antigravity default.
      local pinned="${CAUCE_AGY_MODEL:-$(dotenv_get CAUCE_AGY_MODEL)}"
      if [ -n "$pinned" ]; then
        echo "$pinned"
      else
        case "$suggested" in
          opus) echo "gemini-4-argon-high" ;;
          sonnet) echo "gemini-3.8-flash-high" ;;
          argon) echo "gemini-4-argon-high" ;;
          *) echo "" ;;
        esac
      fi
      ;;
    *)
      echo "$suggested"
      ;;
  esac
}

# shellcheck disable=SC1091
source "$(dirname "${BASH_SOURCE[0]}")/_env.sh"   # sets MAIN_ROOT, CAUCE_HOME, CAUCE_EXTERNAL
export CAUCE_SCRIPTS_DIR="$CAUCE_HOME/scripts"  # python helpers below import from here, whatever the cwd
cd "$CAUCE_HOME"

if [ -d ".venv" ]; then
  # shellcheck disable=SC1091
  source .venv/bin/activate
fi

if [ -z "$OWNER" ]; then
  OWNER="$(git -C "$MAIN_ROOT" config user.name || true)"
fi
if [ -z "$OWNER" ]; then
  echo "error: no owner given and \`git config user.name\` is empty. Run ./orchestration/scripts/setup.sh first, or pass a name: ./orchestration/scripts/autopilot.sh <name>" >&2
  exit 1
fi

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

# build_task_prompt TASK_ID -> echoes "title\n\ndescription" (plus a
# test-paths reminder, if the task declared any) for the given task,
# straight from tasks.yaml. Empty output (no error) if anything goes
# wrong -- the caller just launches without an initial prompt then, same
# as the old behavior.
build_task_prompt() {
  local task_id="$1"
  TASK_ID_ENV="$task_id" python3 - <<'PY'
import os, sys
sys.path.insert(0, os.environ.get("CAUCE_SCRIPTS_DIR", "scripts"))
from common import load_tasks, find_task
task_id = os.environ["TASK_ID_ENV"]
data = load_tasks()
task = find_task(data, task_id)
if task:
    prompt = f"{task['title']}\n\n{task['description']}"
    test_paths = task.get("test_paths") or []
    if test_paths:
        listed = "\n".join(f"  - {p}" for p in test_paths)
        prompt += (
            "\n\nBefore finishing, run and satisfy these declared tests "
            f"(finish_task.py will re-run them and refuse to merge if they fail):\n{listed}"
        )
    prompt += (
        "\n\nTEST POLICY: do NOT run the full test suite (a bare `pytest` over tests/). "
        "Run only the declared tests above plus any existing test file that covers a module you changed "
        "(find them with grep on the module name). Docker-marked tests only when the task touches the sandbox. "
        "The owner runs the full suite at checkpoints; say in your report which tests you ran and which you did not."
    )
    print(prompt)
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
    SUGGESTED_MODEL="$(echo "$IN_FLIGHT" | sed -n '2p')"
    WORKTREE="$(TASK_ID_ENV="$TASK_ID" python3 -c 'import os, sys; sys.path.insert(0, os.environ.get("CAUCE_SCRIPTS_DIR", "scripts")); from common import task_worktree_path; print(task_worktree_path(os.environ["TASK_ID_ENV"]))')"
    echo "Resuming your already-claimed task $TASK_ID at $WORKTREE"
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
    WORKTREE="$(echo "$OUTPUT" | sed -n 's/^ *worktree: *//p')"
    SUGGESTED_MODEL="$(echo "$OUTPUT" | sed -n 's/^ *suggested_model: *//p')"
  fi

  if [ -z "$TASK_ID" ] || [ -z "$WORKTREE" ] || [ ! -d "$WORKTREE" ]; then
    echo "error: could not resolve a task id / worktree from claim_task.py's output, stopping." >&2
    exit 1
  fi

  MODEL_VALUE="$(resolve_model_flag "$AGENT" "$SUGGESTED_MODEL")"
  # Retry: several fleet loops start at once and contend for the board.
  TASK_PROMPT=""
  for _try in 1 2 3 4 5; do
    TASK_PROMPT="$(build_task_prompt "$TASK_ID" 2>/tmp/cauce-prompt-$TASK_ID.err || true)"
    [ -n "$TASK_PROMPT" ] && break
    sleep $((_try * 3))
  done
  [ -z "$TASK_PROMPT" ] && echo "prompt error (see /tmp/cauce-prompt-$TASK_ID.err):" >&2 && tail -5 "/tmp/cauce-prompt-$TASK_ID.err" >&2

  AGENT_ARGS=("$AGENT")
  if [ -n "$MODEL_VALUE" ]; then
    AGENT_ARGS+=(--model "$MODEL_VALUE")
  fi
  if [ "$AGENT" = "agy" ]; then
    AGY_EFFORT="${CAUCE_AGY_EFFORT:-$(dotenv_get CAUCE_AGY_EFFORT)}"
    if [ -n "$AGY_EFFORT" ]; then
      AGENT_ARGS+=(--effort "$AGY_EFFORT")
    fi
    # Approval mode: 'auto' (default here) lets Antigravity run routine steps and
    # ask only when it judges a step risky. CAUCE_AGY_SKIP_PERMISSIONS=1 skips
    # every prompt (--dangerously-skip-permissions); use only in a task worktree.
    AGY_MODE="${CAUCE_AGY_MODE:-$(dotenv_get CAUCE_AGY_MODE)}"
    AGENT_ARGS+=(--mode "${AGY_MODE:-auto}")
    if [ "${CAUCE_AGY_SKIP_PERMISSIONS:-$(dotenv_get CAUCE_AGY_SKIP_PERMISSIONS)}" = "1" ]; then
      AGENT_ARGS+=(--dangerously-skip-permissions)
    fi
  fi
  if [ "$AGENT" = "copilot" ]; then
    COPILOT_EFFORT="${CAUCE_COPILOT_EFFORT:-$(dotenv_get CAUCE_COPILOT_EFFORT)}"
    if [ -n "$COPILOT_EFFORT" ]; then
      AGENT_ARGS+=(--reasoning-effort "$COPILOT_EFFORT")
    fi
  fi
  if [ "$AGENT" = "muse" ]; then
    MUSE_EFFORT="${CAUCE_MUSE_EFFORT:-$(dotenv_get CAUCE_MUSE_EFFORT)}"
    if [ -n "$MUSE_EFFORT" ]; then
      AGENT_ARGS+=(--reasoning-effort "$MUSE_EFFORT")
    fi
  fi
  if [ -n "$TASK_PROMPT" ]; then
    if [ "$AGENT" = "copilot" ] || [ "$AGENT" = "agy" ]; then
      # Copilot and Antigravity take the prompt via -i (interactive + auto-run), not positionally.
      AGENT_ARGS+=(-i "$TASK_PROMPT")
    else
      AGENT_ARGS+=("$TASK_PROMPT")
    fi
  else
    echo "warning: could not load the task prompt from tasks.yaml; the agent will open empty." >&2
  fi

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
    echo " $TASK_ID -- launching ${AGENT_ARGS[0]} (model: ${MODEL_VALUE:-agent default}) in $WORKTREE"
    echo " Normal permission prompts apply. Approve/deny each action as usual."
    echo "=================================================================="
    echo ""

    ( prepare_agent_env "$AGENT"; cd "$WORKTREE" && "${AGENT_ARGS[@]}" ) || true   # agent's own exit code never stops the loop

    echo ""
    echo "------------------------------------------------------------------"
    echo " ${AGENT_ARGS[0]} session for $TASK_ID ended. Session summary:"
    echo ""
    python scripts/task_log.py "$TASK_ID" 2>&1 | sed 's/^/  /' || true
    echo ""
    echo " Before finishing: does the above stay inside this task's declared scope?"
    echo "   cd $WORKTREE && git status && git diff --stat"
    echo "------------------------------------------------------------------"
    read -r -p "[f]inish & push, [r]eopen the agent here, [q]uit autopilot (leaves $TASK_ID claimed): " CHOICE

    case "$CHOICE" in
      f|F)
        if python scripts/finish_task.py --task-id "$TASK_ID"; then
          echo "Finished $TASK_ID. Looking for the next task..."
        else
          echo "finish_task.py reported a problem (see above) — $TASK_ID is left claimed, not finished."
        fi
        break
        ;;
      r|R)
        continue
        ;;
      q|Q)
        echo "Stopping autopilot. $TASK_ID stays claimed — resume it later by re-running this script, or by cd-ing into $WORKTREE yourself."
        exit 0
        ;;
      *)
        echo "please answer f, r, or q"
        ;;
    esac
  done
done
