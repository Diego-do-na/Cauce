#!/usr/bin/env bash
# doctor.sh — one command to know Cauce is ready before a hackathon starts.
#
#   ./orchestration/scripts/doctor.sh
#   CAUCE_TARGET_REPO=~/Desktop/Proyects/MyHack ./orchestration/scripts/doctor.sh
#
# Checks (never changes anything): python + deps, git identity, target repo
# and its base branch / origin / cleanliness, agent CLIs on PATH, agents.yaml,
# the board (validate_board.py) and what each agent would claim right now
# (router.py preview). Exit 1 if something would actually break a run.
set -uo pipefail

# shellcheck disable=SC1091
source "$(dirname "${BASH_SOURCE[0]}")/_env.sh" || exit 1
cd "$CAUCE_HOME" || exit 1
[ -d .venv ] && source .venv/bin/activate

FAIL=0
ok()   { printf '  \033[32mok\033[0m    %s\n' "$1"; }
warn() { printf '  \033[33mwarn\033[0m  %s\n' "$1"; }
bad()  { printf '  \033[31mFAIL\033[0m  %s\n' "$1"; FAIL=1; }

echo "Cauce doctor"
echo ""
echo "Environment"
PYV="$(python -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo none)"
if python -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
  ok "python $PYV"
else
  bad "python 3.10+ needed (found $PYV); run ./orchestration/scripts/setup.sh"
fi
if python -c 'import yaml, dotenv, fastapi, uvicorn' 2>/dev/null; then
  ok "python deps (PyYAML, python-dotenv, fastapi, uvicorn)"
else
  bad "missing python deps; run ./orchestration/scripts/setup.sh"
fi
NAME="$(git -C "$MAIN_ROOT" config user.name || true)"
[ -n "$NAME" ] && ok "git user.name = $NAME" || bad "git user.name is empty (setup.sh sets it)"

echo ""
echo "Target repo"
if [ "$CAUCE_EXTERNAL" = "1" ]; then
  ok "external mode -> $MAIN_ROOT"
else
  ok "internal mode (Cauce lives in $MAIN_ROOT)"
fi
if git -C "$MAIN_ROOT" remote get-url origin >/dev/null 2>&1; then
  ok "origin = $(git -C "$MAIN_ROOT" remote get-url origin)"
else
  bad "no 'origin' remote: worktrees rebase on origin/main and finish pushes there"
fi
if git -C "$MAIN_ROOT" rev-parse --verify --quiet origin/main >/dev/null || git -C "$MAIN_ROOT" rev-parse --verify --quiet origin/master >/dev/null; then
  ok "base branch found on origin"
else
  bad "no origin/main or origin/master yet: push an initial commit first"
fi
DIRTY="$(git -C "$MAIN_ROOT" status --porcelain --untracked-files=no 2>/dev/null)"
if [ -z "$DIRTY" ]; then
  ok "no uncommitted changes to tracked files"
else
  if [ "$CAUCE_EXTERNAL" = "1" ]; then
    bad "uncommitted tracked changes in $MAIN_ROOT: finish refuses to merge until they are committed or stashed"
  else
    warn "uncommitted tracked changes in $MAIN_ROOT (claims pull and commit tasks.yaml here)"
  fi
fi
SHARED_FLAG="${CAUCE_SHARED_BOARD:-$(dotenv_get CAUCE_SHARED_BOARD)}"
if [ "$CAUCE_EXTERNAL" = "1" ] && [ "$SHARED_FLAG" = "1" ]; then
  if git -C "$MAIN_ROOT" ls-remote --exit-code --heads origin cauce/board >/dev/null 2>&1; then
    ok "team board: origin has cauce/board (everyone with CAUCE_SHARED_BOARD=1 shares it)"
  else
    warn "team board enabled but origin has no cauce/board yet: the first claim/add creates it"
  fi
elif [ "$CAUCE_EXTERNAL" = "1" ]; then
  warn "board is local to this machine (CAUCE_SHARED_BOARD=1 to share it with your team)"
fi
TOKEN="${CAUCE_DASHBOARD_TOKEN:-$(dotenv_get CAUCE_DASHBOARD_TOKEN)}"
[ -n "$TOKEN" ] && ok "dashboard actions on (CAUCE_DASHBOARD_TOKEN set)" || warn "dashboard is read only (set CAUCE_DASHBOARD_TOKEN for its action buttons)"
STALE="$(git -C "$MAIN_ROOT" worktree list --porcelain | grep -c '^worktree .*task-' || true)"
[ "$STALE" -gt 0 ] && warn "$STALE task worktree(s) still exist (claimed or left over)" || ok "no leftover task worktrees"

echo ""
echo "Agents"
ENABLED=" $(enabled_agents) "
[ -f "${CAUCE_LOCAL_FILE:-local.yaml}" ] && ok "local.yaml found (cauce init)" || warn "no local.yaml: using every installed agent (run 'cauce init' to choose)"
FOUND=0
for a in claude agy copilot cursor-agent muse; do
  if ! command -v "$a" >/dev/null 2>&1; then
    case "$ENABLED" in *" $a "*) bad "$a is enabled in local.yaml but not installed" ;; *) warn "$a not installed (skipped)" ;; esac
    continue
  fi
  case "$ENABLED" in
    *" $a "*) FOUND=1
      RES="$(python scripts/agent_caps.py resume "$a" 2>/dev/null || true)"
      ok "$a enabled${RES:+ (session resume: $RES)}" ;;
    *) warn "$a installed but disabled on this machine" ;;
  esac
done
[ "$FOUND" = "1" ] || bad "no agent enabled on this machine (cauce init)"
HELPER="$(python scripts/local_config.py helper 2>/dev/null || true)"
[ -n "$HELPER" ] && ok "helper agent for headless jobs: $HELPER" || warn "no helper agent: review, handoff cards, plan and AI checkpoints are off"
if python -c 'import sys; sys.path.insert(0,"scripts"); import router; p=router.load_profiles(); sys.exit(0 if p["agents"] else 1)' 2>/dev/null; then
  ok "agents.yaml loaded (router mode: ${CAUCE_ROUTER:-router})"
else
  warn "agents.yaml missing or empty: router falls back to default profiles"
fi

echo ""
echo "Board"
if python scripts/validate_board.py; then :; else FAIL=1; fi

echo ""
echo "Router preview"
python scripts/router.py preview --owner "$(default_owner)" || warn "router preview failed"

echo ""
if [ "$FAIL" = "0" ]; then
  echo "All good. Start with: cauce fleet   (and cauce dash)"
else
  echo "Fix the FAIL lines above before starting."
fi
exit "$FAIL"
