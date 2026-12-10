#!/usr/bin/env bash
# setup.sh — one-time setup, run once per machine (Paul, Nestor, Diego each
# run this once after cloning the repo).
#
# Usage:
#   ./orchestration/scripts/setup.sh
set -euo pipefail

WIZARD=0
[ "${1:-}" = "--wizard" ] && { WIZARD=1; shift; }

# This script lives at <repo>/orchestration/scripts/setup.sh — everything
# Cauce-only (venv, deps, task board) is kept self-contained under
# orchestration/, out of the way of api/, ml/, console/ etc.
ORCH_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ORCH_ROOT"

if [ ! -d ".venv" ]; then
  echo "Creating virtualenv (orchestration/.venv)..."
  python3 -m venv .venv
fi

# shellcheck disable=SC1091
source .venv/bin/activate
pip install -q --upgrade pip
pip install -q -r requirements.txt

# Which agents this machine runs, helper agent, target repo, shared board:
# asked once (cauce init re-runs it any time). Skipped when not interactive.
if [ "$WIZARD" = "1" ] || { [ ! -f local.yaml ] && [ -t 0 ]; }; then
  python scripts/init_wizard.py "$@"
fi

NAME="$(git config user.name || true)"
if [ -z "$NAME" ]; then
  read -r -p "Your name (used as the Cauce task owner, e.g. Paul/Nestor/Diego): " NAME
  git config user.name "$NAME"
fi

echo ""
echo "Setup complete for '$NAME'."
echo ""
echo "Next steps:"
echo "  ./orchestration/cauce install   # optional: use 'cauce' from anywhere"
echo "  cauce doctor                    # check everything"
echo "  cauce fleet                     # one autopilot per enabled agent"
echo "  cauce dash                      # live dashboard"
