"""
auto_loop.py: modo auto de Cauce para UN agente. Sin preguntas: reclama la
siguiente tarea que este agente puede tomar, lanza el agente sin interfaz
(build_headless_argv) dentro del worktree, y al terminar la cierra con
finish_task.py. Repite hasta que no quede nada para este agente.

    python orchestration/scripts/auto_loop.py --agent codex [--owner Diego]

auto.sh lanza uno por agente, en paralelo. Las reglas que antes cuidaba un
humano en autopilot.sh se vuelven automaticas:

  * sesion sin commits pero con cambios -> Cauce hace el commit por el agente
    (los sandboxes de codex/opencode a veces no pueden escribir en .git);
  * sesion sin cambios, tests que fallan o conflicto -> se registra el
    intento (el siguiente usa un modelo mas fuerte) y se relanza;
  * tras CAUCE_AUTO_MAX_ATTEMPTS intentos (default 3) el agente deja la tarea
    reclamada, la anota y se detiene: ahi hace falta un humano;
  * cada sesion tiene un tope de tiempo (CAUCE_AUTO_TIMEOUT, default 3600 s).

Todo queda en orchestration/logs/auto/<agente>.log y, por sesion, en
orchestration/logs/auto/<tarea>-<agente>-<n>.log.
"""

from __future__ import annotations

import argparse
import os
import re
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from common import CAUCE_HOME, CauceError, load_tasks, read_dotenv, sync_board, task_worktree_path

SCRIPTS = Path(__file__).resolve().parent
LOG_DIR = CAUCE_HOME / "logs" / "auto"
PY = sys.executable
MAX_ATTEMPTS = int(os.environ.get("CAUCE_AUTO_MAX_ATTEMPTS", "3"))
TIMEOUT = int(os.environ.get("CAUCE_AUTO_TIMEOUT", "3600"))
IDLE_SLEEP = int(os.environ.get("CAUCE_AUTO_IDLE", "60"))

_stop = False
_current: subprocess.Popen | None = None


def _on_signal(signum, _frame):  # noqa: ANN001
    global _stop
    _stop = True
    log(f"senal {signum}: detengo la sesion actual y salgo (la tarea queda reclamada)")
    if _current and _current.poll() is None:
        try:
            os.killpg(_current.pid, signal.SIGTERM)
        except OSError:
            pass


signal.signal(signal.SIGTERM, _on_signal)
signal.signal(signal.SIGINT, _on_signal)

AGENT = ""


def log(msg: str) -> None:
    line = f"[{datetime.now():%H:%M:%S}] [{AGENT}] {msg}"
    print(line, flush=True)


def script(name: str, *args: str, check: bool = False, timeout: int = 600) -> subprocess.CompletedProcess:
    return subprocess.run([PY, str(SCRIPTS / name), *args], capture_output=True, text=True,
                          cwd=str(CAUCE_HOME), timeout=timeout, check=check)


def git(worktree: Path, *args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run([PY, str(SCRIPTS / "locked_git.py"), "-C", str(worktree), *args],
                          capture_output=True, text=True, timeout=timeout)


def notify_mac(msg: str) -> None:
    """Aviso de macOS (centro de notificaciones) cuando un agente termina o se detiene."""
    import shutil
    if shutil.which("osascript"):
        safe = msg.replace('"', "'")
        subprocess.run(["osascript", "-e", f'display notification "{safe}" with title "Cauce auto" sound name "Glass"'],
                       capture_output=True, timeout=10)


def allowed_for(task: dict, agent: str) -> bool:
    agents = task.get("agents") or []
    return not agents or agent in agents


def my_claim(owner: str) -> dict | None:
    for t in load_tasks().get("tasks", []):
        if t.get("status") == "claimed" and t.get("owner") == owner:
            return t
    return None


def remaining_for(agent: str) -> list[dict]:
    """Tareas que este agente todavia podria tomar algun dia."""
    return [t for t in load_tasks().get("tasks", [])
            if t.get("status") != "done" and allowed_for(t, agent)]


def claim(owner: str) -> tuple[str, Path] | None:
    r = script("claim_task.py", "--owner", owner)
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode != 0:
        return None
    m = re.search(r"^Claimed ([A-Za-z0-9_-]+):", out, re.M)
    w = re.search(r"^\s*worktree:\s*(.+)$", out, re.M)
    if not m:
        log(f"no entendi la salida de claim_task.py:\n{out[-800:]}")
        return None
    tid = m.group(1)
    wt = Path(w.group(1).strip()) if w else task_worktree_path(tid)
    return tid, wt


def sync_worktree(wt: Path) -> bool:
    git(wt, "fetch", "origin", "--quiet")
    r = git(wt, "rebase", "origin/main", "--quiet")
    if r.returncode != 0:
        git(wt, "rebase", "--abort")
        log(f"rebase sobre origin/main fallo en {wt}: {r.stderr.strip()[-400:]}")
        return False
    return True


def run_agent(task_id: str, wt: Path, attempt: int) -> int:
    from agent_cmd import build_headless_argv  # noqa: PLC0415
    data = load_tasks()
    task = next(t for t in data["tasks"] if t["id"] == task_id)
    argv, extra_env, s = build_headless_argv(AGENT, task, data, read_dotenv(), root=wt)
    if AGENT == "agy" and not s.get("headless"):
        log("aviso: agy no muestra flag headless (-p/--print) en su --help; se lanza con -i y puede quedarse esperando")
    env = {**os.environ, **extra_env, "PWD": str(wt)}  # opencode lee $PWD, no el cwd real
    env.pop("OLDPWD", None)
    session_log = LOG_DIR / f"{task_id}-{AGENT}-{attempt}.log"
    log(f"{task_id}: lanzo {argv[0]} (tier {s['tier']}, modelo {s['model'] or 'default'}) -> {session_log.name}")
    with open(session_log, "w") as fh:
        fh.write(f"$ {' '.join(a if len(a) < 200 else '<prompt>' for a in argv)}\n\n")
        fh.flush()
        try:
            p = subprocess.Popen(argv, cwd=str(wt), env=env, stdout=fh, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL, start_new_session=True)
        except FileNotFoundError:
            log(f"'{argv[0]}' no esta en el PATH")
            return 127
        global _current
        _current = p
        try:
            return p.wait(timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            log(f"{task_id}: la sesion paso {TIMEOUT}s, la corto")
            os.killpg(p.pid, signal.SIGTERM)
            try:
                p.wait(timeout=30)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
            return 124


def commit_leftovers(task_id: str, wt: Path) -> None:
    status = git(wt, "status", "--porcelain").stdout.strip()
    if not status:
        return
    git(wt, "add", "-A")
    git(wt, "reset", "--quiet", "--", ".cauce-handoff.md")
    r = git(wt, "commit", "--quiet", "-m", f"wip({task_id}): cambios de {AGENT} que no alcanzo a commitear")
    if r.returncode == 0:
        log(f"{task_id}: hice commit de los cambios sueltos de {AGENT}")


def commits_ahead(wt: Path) -> int:
    r = git(wt, "rev-list", "--count", "origin/main..HEAD")
    try:
        return int(r.stdout.strip() or 0)
    except ValueError:
        return 0


def record(task_id: str, reason: str) -> None:
    from task_event import record_failure  # noqa: PLC0415
    try:
        record_failure(task_id, reason)
    except CauceError as exc:
        log(f"no pude registrar el intento fallido: {exc}")


def main() -> None:
    global AGENT
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent", required=True)
    ap.add_argument("--owner", default=os.environ.get("CAUCE_OWNER", "Diego"))
    args = ap.parse_args()
    AGENT = args.agent
    owner = args.owner if args.owner.endswith(f"-{AGENT}") else f"{args.owner}-{AGENT}"
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    tries: dict[str, int] = {}
    log(f"modo auto iniciado como {owner}")

    while not _stop:
        try:
            sync_board()
        except CauceError:
            pass
        current = my_claim(owner)
        if current:
            task_id, wt = current["id"], task_worktree_path(current["id"])
            log(f"retomo {task_id}")
        else:
            got = claim(owner)
            if not got:
                left = remaining_for(AGENT)
                if not left:
                    log("no queda nada para este agente. Termine.")
                    return
                ids = ", ".join(t["id"] for t in left[:8])
                log(f"nada reclamable por ahora (pendientes: {ids}); espero {IDLE_SLEEP}s")
                time.sleep(IDLE_SLEEP)
                continue
            task_id, wt = got
            log(f"reclame {task_id} en {wt}")

        if not wt.is_dir():
            log(f"el worktree {wt} no existe; detengo este agente")
            return
        if not sync_worktree(wt):
            record(task_id, "rebase sobre main con conflicto antes de lanzar")
            tries[task_id] = tries.get(task_id, 0) + 1
        else:
            n = tries.get(task_id, 0) + 1
            started = time.time()
            code = run_agent(task_id, wt, n)
            if _stop:
                return
            if code != 0 and time.time() - started < 15:
                tail = (LOG_DIR / f"{task_id}-{AGENT}-{n}.log").read_text(errors="replace")[-600:]
                log(f"{task_id}: {AGENT} fallo al arrancar (codigo {code}). No cuento el intento y detengo "
                    f"este agente; revisa el comando:\n{tail}")
                return
            commit_leftovers(task_id, wt)
            if commits_ahead(wt) == 0:
                log(f"{task_id}: la sesion termino (codigo {code}) sin cambios")
                record(task_id, f"la sesion de {AGENT} termino sin cambios (codigo {code})")
                tries[task_id] = n
            else:
                r = script("finish_task.py", "--task-id", task_id, timeout=3600)
                tail = ((r.stdout or "") + (r.stderr or "")).strip()[-1200:]
                with open(LOG_DIR / f"{task_id}-{AGENT}-{n}.log", "a") as fh:
                    fh.write("\n\n=== finish_task.py ===\n" + tail + "\n")
                if r.returncode == 0:
                    log(f"{task_id}: terminada e integrada a main")
                    tries.pop(task_id, None)
                    continue
                log(f"{task_id}: finish fallo; reintento con mas contexto\n{tail[-400:]}")
                tries[task_id] = n

        if tries.get(task_id, 0) >= MAX_ATTEMPTS:
            script("task_event.py", "note", task_id,
                   f"modo auto: {AGENT} fallo {MAX_ATTEMPTS} veces; necesita revision humana")
            log(f"{task_id}: {MAX_ATTEMPTS} intentos fallidos. La dejo reclamada para revision y detengo este agente.")
            return


if __name__ == "__main__":
    try:
        main()
    finally:
        left = [t["id"] for t in load_tasks().get("tasks", []) if t.get("status") != "done"]
        mine = [t for t in remaining_for(AGENT)] if AGENT else []
        if not mine:
            notify_mac(f"{AGENT} termino. Pendientes en el tablero: {', '.join(left) or 'ninguna'}")
        else:
            notify_mac(f"{AGENT} se detuvo con {mine[0]['id']} pendiente: revisa logs/auto/{AGENT}.log")
