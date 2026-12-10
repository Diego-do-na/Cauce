#!/usr/bin/env bash
# _env.sh — sourced (not executed) by every Cauce wrapper script. It decides
# WHERE Cauce lives and WHICH repo it works on, so the wrappers don't each
# re-derive it.
#
# After sourcing, these are set:
#   CAUCE_EXTERNAL   1 if Cauce is working on a different repo than the one
#                    it lives in (CAUCE_TARGET_REPO is set), else 0.
#   MAIN_ROOT        main checkout of the repo the agents work on.
#   CAUCE_HOME       Cauce's own `orchestration/` folder (scripts, venv,
#                    .env, boards/). The wrappers `cd` here.
#
# Pointing Cauce at another repo (any of these, first one wins):
#   CAUCE_TARGET_REPO=~/Desktop/Proyects/Exhibit-A ./orchestration/scripts/work.sh
#   export CAUCE_TARGET_REPO=...            # for the whole terminal session
#   CAUCE_TARGET_REPO=... in orchestration/.env   # permanent default
#
# Unset => original behaviour: Cauce lives inside the repo it manages.

_CAUCE_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_CAUCE_SCRIPT_HOME="$(dirname "$_CAUCE_SCRIPT_DIR")"

# dotenv_get KEY -> prints KEY's value from orchestration/.env (empty if
# missing). Reads one key on purpose instead of sourcing the whole file:
# .env also holds Discord tokens, which have no business in an agent's
# environment.
dotenv_get() {
  local key="$1" file="$_CAUCE_SCRIPT_HOME/.env"
  [ -f "$file" ] || return 0
  grep -E "^[[:space:]]*(export[[:space:]]+)?${key}=" "$file" | tail -n 1 \
    | sed -E "s/^[[:space:]]*(export[[:space:]]+)?${key}=//; s/^[\"']//; s/[\"'][[:space:]]*\$//" || true
}

if [ -z "${CAUCE_TARGET_REPO:-}" ]; then
  _cauce_from_env="$(dotenv_get CAUCE_TARGET_REPO)"
  if [ -n "$_cauce_from_env" ]; then
    CAUCE_TARGET_REPO="$_cauce_from_env"
  fi
fi

if [ -n "${CAUCE_TARGET_REPO:-}" ]; then
  CAUCE_TARGET_REPO="${CAUCE_TARGET_REPO/#\~/$HOME}"
  export CAUCE_TARGET_REPO
  if ! MAIN_ROOT="$(git -C "$CAUCE_TARGET_REPO" worktree list --porcelain 2>/dev/null | awk 'NR==1{sub(/^worktree /,""); print; exit}')" \
     || [ -z "$MAIN_ROOT" ]; then
    echo "error: CAUCE_TARGET_REPO='$CAUCE_TARGET_REPO' is not a git repository." >&2
    return 1 2>/dev/null || exit 1
  fi
  CAUCE_HOME="$_CAUCE_SCRIPT_HOME"
  CAUCE_EXTERNAL=1
else
  MAIN_ROOT="$(git worktree list --porcelain | awk 'NR==1{sub(/^worktree /,""); print; exit}')"
  CAUCE_HOME="$MAIN_ROOT/orchestration"
  CAUCE_EXTERNAL=0
fi

# prepare_agent_env AGENT -> per-agent environment, applied right before
# launch. Today only `muse` needs something: Meta's CLI reads META_API_KEY
# (it takes precedence over a `muse login` session). If the key is in
# orchestration/.env it is exported for muse only — never for other agents.
# Without it, muse falls back to whatever `muse login` stored.
prepare_agent_env() {
  case "$1" in
    muse)
      if [ -z "${META_API_KEY:-}" ]; then
        local key
        key="$(dotenv_get META_API_KEY)"
        if [ -n "$key" ]; then
          export META_API_KEY="$key"
        fi
      fi
      ;;
  esac
}

# cauce_py ARGS... -> run python with Cauce's venv if it has one.
cauce_py() {
  if [ -x "$CAUCE_HOME/.venv/bin/python" ]; then "$CAUCE_HOME/.venv/bin/python" "$@"; else python3 "$@"; fi
}

# default_owner -> local.yaml owner, else git user.name, else empty.
default_owner() {
  local o=""
  o="$(cd "$CAUCE_HOME" && cauce_py scripts/local_config.py get owner 2>/dev/null || true)"
  [ -z "$o" ] && o="$(git -C "$MAIN_ROOT" config user.name 2>/dev/null || true)"
  echo "$o"
}

# enabled_agents -> the agent CLIs this machine runs (local.yaml, else installed ones).
enabled_agents() {
  (cd "$CAUCE_HOME" && cauce_py scripts/local_config.py agents 2>/dev/null) || true
}
