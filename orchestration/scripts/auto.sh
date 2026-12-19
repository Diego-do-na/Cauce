#!/usr/bin/env bash
# auto.sh — modo auto de Cauce: todos los agentes trabajan en paralelo, sin
# pedirte nada, hasta que se terminen las tareas.
#
#   ./orchestration/scripts/auto.sh start [agente...]   # setup si hace falta + arranca (default: claude codex agy opencode)
#   ./orchestration/scripts/auto.sh status              # tablero + ultimas lineas de cada agente
#   ./orchestration/scripts/auto.sh logs [agente]       # seguir el log en vivo
#   ./orchestration/scripts/auto.sh stop                # detener todo (las tareas quedan reclamadas)
#   ./orchestration/scripts/auto.sh setup               # solo preparar, sin arrancar
#
# Cauce dentro de Cauce: ESTA copia de Cauce (la v2.1 estable) es el
# orquestador, y trabaja sobre otro clon, ../cauce-v3, en modo externo.
# El "origin" de ese clon es un repo bare local (../cauce-v3.git): cada tarea
# terminada se integra a main ahi, nada sube a GitHub. Al final revisas y
# haces tu el push:  cd ../cauce-v3 && git push github main
#
# Permisos: limitados al worktree de cada tarea (claude -p con lista de
# herramientas permitidas, codex exec --full-auto, opencode con reglas que
# niegan salir del directorio y hacer push). Nada usa bypass total.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CAUCE_HOME="$(cd "$HERE/.." && pwd)"
RUNNER_REPO="$(cd "$CAUCE_HOME/.." && pwd)"
PARENT="$(cd "$RUNNER_REPO/.." && pwd)"
TARGET="${CAUCE_AUTO_TARGET:-$PARENT/cauce-v3}"
BARE="${CAUCE_AUTO_BARE:-$PARENT/cauce-v3.git}"
BOARD_DIR="$CAUCE_HOME/boards/$(basename "$TARGET")"
SEED="$CAUCE_HOME/v3/tasks.seed.yaml"
LOG_DIR="$CAUCE_HOME/logs/auto"
PIDS="$LOG_DIR/pids"
PY="$CAUCE_HOME/.venv/bin/python"
[ -x "$PY" ] || PY="python3"
DEFAULT_AGENTS=(claude codex agy opencode)

export CAUCE_TARGET_REPO="$TARGET"
export CAUCE_TEST_CMD="${CAUCE_AUTO_TEST_CMD:-$PY -m pytest -q}"
export CAUCE_OWNER="${CAUCE_OWNER:-Diego}"

dotenv_get() { grep -E "^$1=" "$CAUCE_HOME/.env" 2>/dev/null | tail -1 | cut -d= -f2- | sed -e "s/^'//" -e "s/'$//" -e 's/^"//' -e 's/"$//' || true; }

setup() {
  echo "== Cauce auto: preparando"
  if [ ! -d "$BARE" ]; then
    echo "-> creo el origin local $BARE (copia de $RUNNER_REPO)"
    git clone --quiet --bare "$RUNNER_REPO" "$BARE"
  fi
  if [ ! -d "$TARGET/.git" ]; then
    echo "-> creo el clon de trabajo $TARGET"
    git clone --quiet "$BARE" "$TARGET"
    GH="$(git -C "$RUNNER_REPO" remote get-url origin 2>/dev/null || true)"
    [ -n "$GH" ] && git -C "$TARGET" remote add github "$GH"
    git -C "$TARGET" config user.name "$(git -C "$RUNNER_REPO" config user.name || echo Diego)"
    git -C "$TARGET" config user.email "$(git -C "$RUNNER_REPO" config user.email || echo diego@localhost)"
  fi
  mkdir -p "$BOARD_DIR" "$LOG_DIR"
  if [ ! -f "$BOARD_DIR/tasks.yaml" ]; then
    echo "-> cargo las tareas del plan v3 en $BOARD_DIR/tasks.yaml"
    cp "$SEED" "$BOARD_DIR/tasks.yaml"
  fi
  if ! "$PY" -c "import pytest" 2>/dev/null; then
    echo "-> instalo pytest en el venv de Cauce"
    "$PY" -m pip install --quiet pytest
  fi
  for a in "${AGENTS[@]}"; do
    if ! command -v "$a" >/dev/null 2>&1; then echo "   aviso: '$a' no esta en el PATH; ese agente no arrancara"; fi
  done
  if [[ " ${AGENTS[*]} " == *" opencode "* ]]; then
    if [ -z "${CAUCE_OPENCODE_MODEL:-}" ]; then CAUCE_OPENCODE_MODEL="$(dotenv_get CAUCE_OPENCODE_MODEL)"; fi
    if [ -z "${CAUCE_OPENCODE_MODEL:-}" ] && command -v opencode >/dev/null 2>&1; then
      CAUCE_OPENCODE_MODEL="$(opencode models 2>/dev/null | grep -i 'qwen4' | grep -i '35b' | head -1 | awk '{print $1}' || true)"
    fi
    if [ -n "${CAUCE_OPENCODE_MODEL:-}" ]; then
      export CAUCE_OPENCODE_MODEL
      echo "-> opencode usara el modelo local: $CAUCE_OPENCODE_MODEL"
    else
      echo "   aviso: no encontre un Qwen4 35B en 'opencode models'. Ponlo en orchestration/.env:"
      echo "          CAUCE_OPENCODE_MODEL=<provider/model tal como lo lista opencode models>"
    fi
  fi
  (cd "$CAUCE_HOME" && "$PY" scripts/validate_board.py >/dev/null 2>&1) && echo "-> tablero valido" || echo "   aviso: validate_board.py reporto problemas (python scripts/validate_board.py)"
}

start() {
  setup
  : > "$PIDS"
  for a in "${AGENTS[@]}"; do
    command -v "$a" >/dev/null 2>&1 || continue
    nohup "$PY" "$HERE/auto_loop.py" --agent "$a" --owner "$CAUCE_OWNER" >> "$LOG_DIR/$a.log" 2>&1 &
    pid=$!
    echo "$a $pid" >> "$PIDS"
    if command -v caffeinate >/dev/null 2>&1; then caffeinate -i -w "$pid" >/dev/null 2>&1 & fi
    echo "-> $a trabajando (pid $pid, log: orchestration/logs/auto/$a.log)"
  done
  echo ""
  echo "Listo. Puedes cerrar esta terminal: los agentes siguen y la Mac no se duerme mientras trabajan."
  echo "Ver avance:  ./orchestration/scripts/auto.sh status    |   detener:  ./orchestration/scripts/auto.sh stop"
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
  while read -r a pid; do kill "$pid" 2>/dev/null && echo "detengo $a ($pid)"; done < "$PIDS"
  echo "Cada agente termina su sesion actual y se detiene; sus tareas quedan reclamadas y 'start' las retoma."
}

CMD="${1:-start}"; [ "$#" -gt 0 ] && shift
AGENTS=("$@"); [ "${#AGENTS[@]}" -eq 0 ] && AGENTS=("${DEFAULT_AGENTS[@]}")
case "$CMD" in
  start) start ;;
  setup) setup ;;
  status) status ;;
  stop) stop ;;
  logs) tail -f "$LOG_DIR/${AGENTS[0]:-claude}.log" ;;
  *) echo "uso: auto.sh start|status|logs|stop|setup [agente...]"; exit 2 ;;
esac
