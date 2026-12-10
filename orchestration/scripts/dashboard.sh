#!/usr/bin/env bash
# dashboard.sh — start the read-only Cauce board monitor. Run this on ONE
# machine (whoever wants to watch the board live); it never writes to git
# and doesn't interfere with anyone's in-progress work.
#
# Usage:
#   ./orchestration/scripts/dashboard.sh              # serves http://localhost:8000
#   PORT=8080 ./orchestration/scripts/dashboard.sh    # different port
set -euo pipefail

# shellcheck disable=SC1091
source "$(dirname "${BASH_SOURCE[0]}")/_env.sh"   # sets MAIN_ROOT, CAUCE_HOME, CAUCE_EXTERNAL
cd "$CAUCE_HOME"

if [ -d ".venv" ]; then
  # shellcheck disable=SC1091
  source .venv/bin/activate
fi

PORT="${PORT:-8000}"

if [ "$CAUCE_EXTERNAL" = "1" ]; then
  # External target: read the local board file and the target repo's own
  # branches directly (read-only `git log`) -- no mirror clone, so the view
  # is live. Run one dashboard per target on different ports if you juggle
  # several repos:  CAUCE_TARGET_REPO=~/x PORT=8001 ./dashboard.sh
  echo "Target repo: $MAIN_ROOT"
  echo "Board:       $CAUCE_HOME/boards/$(basename "$MAIN_ROOT")/tasks.yaml"
else
  export CAUCE_REPO_URL="${CAUCE_REPO_URL:-$(git remote get-url origin 2>/dev/null || echo "$MAIN_ROOT")}"
  echo "Mirroring: $CAUCE_REPO_URL"
fi
echo "Dashboard: http://localhost:$PORT"

cd boss-dashboard
exec uvicorn app:app --host 0.0.0.0 --port "$PORT"
