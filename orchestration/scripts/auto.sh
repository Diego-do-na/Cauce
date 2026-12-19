#!/usr/bin/env bash
# auto.sh — modo auto de Cauce: todos los agentes trabajan en paralelo, sin
# pedirte nada, hasta que se terminen las tareas.
#
#   ./orchestration/cauce auto start [agente...]   # setup si hace falta + arranca (default: los agentes de tu local.yaml)
#   ./orchestration/cauce auto status              # tablero + ultimas lineas de cada agente
#   ./orchestration/cauce auto logs [agente]       # seguir el log en vivo
#   ./orchestration/cauce auto dash                # dashboard web del tablero (http://localhost:8000)
#   ./orchestration/cauce auto stop [agente...]    # detener todo o solo esos (las tareas quedan reclamadas)
#   ./orchestration/cauce auto setup               # solo preparar, sin arrancar
#
# Trabaja sobre el repo donde estas parado (o CAUCE_AUTO_TARGET). Cada agente
# usa su propio worktree; al terminar, finish_task prueba e integra a main.
# OJO: ese "main" se sube al origin del repo objetivo (finish_task hace push).
# Si quieres revisar antes de subir, apunta el repo a un origin local.
#
# Permisos: limitados al worktree de cada tarea (claude -p con lista de
# herramientas permitidas, codex exec --full-auto, opencode con reglas que
# niegan salir del directorio y hacer push). Nada usa bypass total.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CAUCE_HOME="$(cd "$HERE/.." && pwd)"
RUNNER_REPO="$(cd "$CAUCE_HOME/.." && pwd)"
PARENT="$(cd "$RUNNER_REPO/.." && pwd)"
# Target repo: CAUCE_AUTO_TARGET, else the git repo you are standing in.
TARGET="${CAUCE_AUTO_TARGET:-$(git rev-parse --show-toplevel 2>/dev/null || true)}"
if [ -z "$TARGET" ]; then echo "Ejecuta esto dentro del repo a trabajar, o define CAUCE_AUTO_TARGET." >&2; exit 2; fi
BOARD_DIR="$CAUCE_HOME/boards/$(basename "$TARGET")"
LOG_DIR="$CAUCE_HOME/logs/auto"
PIDS="$LOG_DIR/pids"
PY="$CAUCE_HOME/.venv/bin/python"
[ -x "$PY" ] || PY="python3"
# Agents: this machine's local.yaml (cauce init), else the four known ones.
DEFAULT_AGENTS=()
read -ra DEFAULT_AGENTS < <(cd "$CAUCE_HOME" && "$PY" scripts/local_config.py agents 2>/dev/null || true)
[ "${#DEFAULT_AGENTS[@]}" -eq 0 ] && DEFAULT_AGENTS=(claude codex agy opencode)

export CAUCE_TARGET_REPO="$TARGET"
export CAUCE_TEST_CMD="${CAUCE_AUTO_TEST_CMD:-$PY -m pytest -q}"
export CAUCE_OWNER="${CAUCE_OWNER:-Diego}"

dotenv_get() { grep -E "^$1=" "$CAUCE_HOME/.env" 2>/dev/null | tail -1 | cut -d= -f2- | sed -e "s/^'//" -e "s/'$//" -e 's/^"//' -e 's/"$//' || true; }

setup() {
  echo "== Cauce auto: preparando"
  mkdir -p "$BOARD_DIR" "$LOG_DIR"
  if [ ! -f "$BOARD_DIR/tasks.yaml" ]; then
    echo "-> tablero vacio en $BOARD_DIR/tasks.yaml (agrega tareas con: cauce add ... / cauce plan spec.md)"
    printf 'tasks: []\n' > "$BOARD_DIR/tasks.yaml"
  fi
  if ! "$PY" -c "import pytest" 2>/dev/null; then
    echo "-> instalo pytest en el venv de Cauce"
    "$PY" -m pip install --quiet pytest
  fi
  for a in "${AGENTS[@]}"; do
    if ! command -v "$a" >/dev/null 2>&1; then echo "   aviso: '$a' no esta en el PATH; ese agente no arrancara"; fi
  done
  if [[ " ${AGENTS[*]} " == *" opencode "* ]]; then
    # opencode SOLO con modelo local: el modelo sale de CAUCE_OPENCODE_MODEL o del
    # "model" de CAUCE_OPENCODE_CONFIG (el OPENCODE_CONFIG_CONTENT que da Magnitude).
    [ -z "${CAUCE_OPENCODE_MODEL:-}" ] && CAUCE_OPENCODE_MODEL="$(dotenv_get CAUCE_OPENCODE_MODEL)"
    OC_CFG="${CAUCE_OPENCODE_CONFIG:-$(dotenv_get CAUCE_OPENCODE_CONFIG)}"
    if [ -z "${CAUCE_OPENCODE_MODEL:-}" ] && [ -n "$OC_CFG" ]; then
      CAUCE_OPENCODE_MODEL="$(printf '%s' "$OC_CFG" | "$PY" -c 'import json,sys; print(json.load(sys.stdin).get("model",""))' 2>/dev/null || true)"
    fi
    if [ -z "${CAUCE_OPENCODE_MODEL:-}" ] && command -v opencode >/dev/null 2>&1; then
      CAUCE_OPENCODE_MODEL="$(opencode models 2>/dev/null | grep -i 'qwen4' | grep -i '35b' | head -1 | awk '{print $1}' || true)"
    fi
    if [ -n "${CAUCE_OPENCODE_MODEL:-}" ]; then
      export CAUCE_OPENCODE_MODEL
      echo "-> opencode usara el modelo local: $CAUCE_OPENCODE_MODEL"
    else
      echo "   aviso: opencode NO arranca: no hay modelo local configurado (no uso modelos en la nube)."
      echo "          Pega en orchestration/.env la linea de Magnitude asi:"
      echo "          CAUCE_OPENCODE_CONFIG='{\"model\":\"magnitude/...\", ...}'"
      NEW=(); for a in "${AGENTS[@]}"; do [ "$a" != opencode ] && NEW+=("$a"); done; AGENTS=("${NEW[@]}")
    fi
  fi
  (cd "$CAUCE_HOME" && "$PY" scripts/validate_board.py >/dev/null 2>&1) && echo "-> tablero valido" || echo "   aviso: validate_board.py reporto problemas (python scripts/validate_board.py)"
}

start() {
  setup
  touch "$PIDS"
  for a in "${AGENTS[@]}"; do
    command -v "$a" >/dev/null 2>&1 || continue
    if grep -q "^$a " "$PIDS" && kill -0 "$(grep "^$a " "$PIDS" | tail -1 | cut -d' ' -f2)" 2>/dev/null; then
      echo "-> $a ya esta trabajando"; continue
    fi
    grep -v "^$a " "$PIDS" > "$PIDS.tmp" || true; mv "$PIDS.tmp" "$PIDS"
    nohup "$PY" "$HERE/auto_loop.py" --agent "$a" --owner "$CAUCE_OWNER" >> "$LOG_DIR/$a.log" 2>&1 &
    pid=$!
    echo "$a $pid" >> "$PIDS"
    if command -v caffeinate >/dev/null 2>&1; then caffeinate -i -w "$pid" >/dev/null 2>&1 & fi
    echo "-> $a trabajando (pid $pid, log: orchestration/logs/auto/$a.log)"
  done
  echo ""
  echo "Listo. Puedes cerrar esta terminal: los agentes siguen y la Mac no se duerme mientras trabajan."
  echo "Ver avance:  ./orchestration/cauce auto status    |   detener:  ./orchestration/cauce auto stop"
}

status() {
  (cd "$CAUCE_HOME" && "$PY" scripts/board_status.py 2>/dev/null) || true
  echo ""
  [ -f "$PIDS" ] && while read -r a pid; do
    if kill -0 "$pid" 2>/dev/null; then st="trabajando"; else st="detenido"; fi
    echo "== $a ($st)"; tail -3 "$LOG_DIR/$a.log" 2>/dev/null | sed 's/^/   /'
  done < "$PIDS"
}

stop() {
  [ -f "$PIDS" ] || { echo "no hay agentes corriendo"; return; }
  while read -r a pid; do
    if [ "$STOP_ALL" = 1 ] || [[ " ${AGENTS[*]} " == *" $a "* ]]; then kill "$pid" 2>/dev/null && echo "detengo $a ($pid)"; fi
  done < "$PIDS"
  echo "Las tareas en curso quedan reclamadas; 'start' las retoma donde iban."
}

CMD="${1:-start}"; [ "$#" -gt 0 ] && shift
STOP_ALL=0; [ "$#" -eq 0 ] && STOP_ALL=1
AGENTS=("$@"); [ "${#AGENTS[@]}" -eq 0 ] && AGENTS=("${DEFAULT_AGENTS[@]}")
case "$CMD" in
  start) start ;;
  setup) setup ;;
  status) status ;;
  stop) stop ;;
  dash) cd "$CAUCE_HOME" && exec "$HERE/dashboard.sh" ;;
  logs) tail -f "$LOG_DIR/${AGENTS[0]:-claude}.log" ;;
  *) echo "uso: cauce auto start|status|logs|dash|stop|setup [agente...]"; exit 2 ;;
esac
