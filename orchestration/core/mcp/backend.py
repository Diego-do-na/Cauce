"""What the MCP tools act on: the local store, the existing Cauce scripts and
the identity of the agent on the other end of the pipe.

The tools never reimplement claim/finish: board writes still go through
``claim_task.py``, ``finish_task.py``, ``task_event.py`` and ``memory.py`` (run
as subprocesses from the MAIN checkout, the only place they accept), so the Git
lock, scope checks, declared tests and the merge into main behave exactly as in
the CLI. Reads go through ``core.store.Store``.

Tests swap the whole thing: ``use(Backend(store=..., runner=fake))``.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

from ..store import Store, main_checkout

Runner = Callable[[str, Sequence[str]], subprocess.CompletedProcess]

SCRIPT_TIMEOUT_S = float(os.environ.get("CAUCE_MCP_SCRIPT_TIMEOUT", "3600"))
OUTPUT_TAIL = 4000


class Backend:
    def __init__(self, store: Store | None = None, root: Path | str | None = None,
                 runner: Runner | None = None, owner: str | None = None,
                 worktrees: Callable[[], dict[str, str]] | None = None):
        self._store = store
        self.root = Path(root) if root is not None else main_checkout()
        self._runner = runner
        self._owner = owner
        self._worktrees = worktrees

    # -- state --------------------------------------------------------------

    @property
    def store(self) -> Store:
        if self._store is None:
            self._store = Store.open()
        return self._store

    def resync(self) -> None:
        """Re-read tasks.yaml after a script changed it (no-op without a file)."""
        st = self.store
        if st.tasks_file is not None and Path(st.tasks_file).exists():
            st.sync_from_yaml(force=True)

    # -- identity -----------------------------------------------------------

    def owner(self, owner: str | None = None, agent: str | None = None) -> str:
        """Explicit owner > $CAUCE_OWNER > git user.name, suffixed with
        ``-<agent>`` (fleet.sh's convention) when an agent is given and the
        name doesn't carry it yet."""
        name = (owner or self._owner or os.environ.get("CAUCE_OWNER", "").strip()
                or self._git_user() or "agent")
        if agent and not owner and not name.endswith(f"-{agent}"):
            name = f"{name}-{agent}"
        return name

    def _git_user(self) -> str:
        try:
            out = subprocess.run(["git", "config", "user.name"], cwd=self.root,
                                 capture_output=True, text=True, timeout=10)
            return out.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""

    # -- scripts ------------------------------------------------------------

    def run_script(self, name: str, args: Sequence[str]) -> subprocess.CompletedProcess:
        """Run ``orchestration/scripts/<name>.py`` from the main checkout."""
        if self._runner is not None:
            return self._runner(name, list(args))
        script = self.root / "orchestration" / "scripts" / f"{name}.py"
        try:
            return subprocess.run([sys.executable, str(script), *args], cwd=self.root,
                                  capture_output=True, text=True, timeout=SCRIPT_TIMEOUT_S,
                                  stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as exc:
            return subprocess.CompletedProcess(exc.cmd, 124, _text(exc.stdout),
                                               _text(exc.stderr) + f"\ntimed out after {SCRIPT_TIMEOUT_S:.0f}s")

    # -- worktrees ----------------------------------------------------------

    def worktree(self, task_id: str) -> str | None:
        """Path of the worktree checked out on ``task/<id>``, if any."""
        found = (self._worktrees or self._git_worktrees)()
        return found.get(f"task/{task_id}")

    def _git_worktrees(self) -> dict[str, str]:
        try:
            out = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=self.root,
                                 capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            return {}
        result, path = {}, None
        for line in out.splitlines():
            if line.startswith("worktree "):
                path = line[len("worktree "):]
            elif line.startswith("branch refs/heads/") and path:
                result[line[len("branch refs/heads/"):]] = path
        return result


def _text(value: Any) -> str:
    if value is None:
        return ""
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)


def output_of(proc: subprocess.CompletedProcess) -> str:
    """Last OUTPUT_TAIL chars of stdout+stderr, what an agent needs to react."""
    text = (_text(proc.stdout).strip() + "\n" + _text(proc.stderr).strip()).strip()
    return text[-OUTPUT_TAIL:]


_CURRENT: Backend | None = None


def get() -> Backend:
    global _CURRENT
    if _CURRENT is None:
        _CURRENT = Backend()
    return _CURRENT


def use(backend: Backend | None) -> Backend | None:
    """Install ``backend`` for every tool (None resets to the lazy default).
    Returns the previous one."""
    global _CURRENT
    prev, _CURRENT = _CURRENT, backend
    return prev
