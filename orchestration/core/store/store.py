"""SQLite-backed local state for Cauce v3.

Git (tasks.yaml) stays the shared source of truth; this store is a fast,
persistent local mirror plus the tables that never go through Git (events
index, graph index, summaries, library index, local memory).

    from core.store import Store
    with Store.open() as st:                 # rebuilds from tasks.yaml on open
        st.get_task("C03"); st.eligible_tasks()
        st.claim_via_git(mutate_fn, "claim C03")   # Git lock, then resync

Reads auto-refresh: if tasks.yaml changed on disk (a pull, another script),
the next read resyncs before answering. Pure stdlib except PyYAML, which is
imported only when tasks.yaml is actually parsed.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from .migrations import migrate

ORCH_DIR = Path(__file__).resolve().parents[2]  # .../orchestration
SCRIPTS_DIR = ORCH_DIR / "scripts"
BUSY_TIMEOUT_MS = 10_000


# ---------------------------------------------------------------------------
# paths
# ---------------------------------------------------------------------------

def main_checkout(start: Path | None = None) -> Path:
    """Root of the MAIN checkout, even when ``start`` is inside a linked
    worktree, so every worktree of a repo shares one state DB. Filesystem
    only (no git subprocess). Falls back to the dir holding orchestration/."""
    here = Path(start or ORCH_DIR).resolve()
    for d in (here, *here.parents):
        dot = d / ".git"
        if dot.is_dir():
            return d
        if dot.is_file():
            text = dot.read_text(encoding="utf-8").strip()
            if text.startswith("gitdir:"):
                gitdir = (d / text.split(":", 1)[1].strip()).resolve()
                common_file = gitdir / "commondir"
                if common_file.is_file():
                    common = (gitdir / common_file.read_text(encoding="utf-8").strip()).resolve()
                    return common.parent if common.name == ".git" else common
            return d
    return ORCH_DIR.parent


def default_db_path(start: Path | None = None) -> Path:
    """``$CAUCE_STATE_DB`` if set, else ``<main checkout>/orchestration/state/<repo>.db``.
    In external-target mode (``CAUCE_TARGET_REPO``) ``<repo>`` is the target's name."""
    env = os.environ.get("CAUCE_STATE_DB", "").strip()
    if env:
        return Path(env).expanduser()
    root = main_checkout(start)
    target = os.environ.get("CAUCE_TARGET_REPO", "").strip()
    name = Path(target).expanduser().resolve().name if target else root.name
    return root / "orchestration" / "state" / f"{name}.db"


def _common():
    """scripts/common.py, imported lazily (it runs git and loads .env on import)."""
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    import common  # noqa: PLC0415
    return common


def default_tasks_file() -> Path:
    return Path(_common().TASKS_FILE)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=False, default=str)


def _load(text: str | None, default: Any = None) -> Any:
    return default if text is None else json.loads(text)


def _str(value: Any) -> str | None:
    return None if value is None else str(value)


def _list(value: Any) -> list:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def file_sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# the store
# ---------------------------------------------------------------------------

class Store:
    def __init__(self, path: Path | str | None = None, tasks_file: Path | str | None = None,
                 auto_refresh: bool = True):
        self.path = Path(path) if path is not None else default_db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.tasks_file = Path(tasks_file) if tasks_file is not None else None
        self.auto_refresh = auto_refresh
        # isolation_level=None: we manage transactions explicitly.
        self.conn = sqlite3.connect(str(self.path), timeout=BUSY_TIMEOUT_MS / 1000,
                                    isolation_level=None, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        self.version = migrate(self.conn)

    @classmethod
    def open(cls, path: Path | str | None = None, tasks_file: Path | str | None = None,
             rebuild: bool = True) -> "Store":
        """Open (creating/migrating) the DB and rebuild the tasks mirror from
        tasks.yaml. ``tasks_file`` defaults to scripts/common.py's TASKS_FILE."""
        if tasks_file is None and rebuild:
            tasks_file = default_tasks_file()
        st = cls(path, tasks_file)
        if rebuild and st.tasks_file is not None:
            st.sync_from_yaml(force=True)
        return st

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """BEGIN IMMEDIATE ... COMMIT (ROLLBACK on error). Re-entrant."""
        if self.conn.in_transaction:
            yield self.conn
            return
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        self.conn.execute("COMMIT")

    # -- meta ---------------------------------------------------------------

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return default if row is None else row[0]

    def set_meta(self, key: str, value: Any) -> None:
        with self.transaction() as c:
            c.execute("INSERT INTO meta(key, value) VALUES(?, ?) "
                      "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, _str(value)))

    # -- tasks mirror -------------------------------------------------------

    def _file_stamp(self) -> str | None:
        if self.tasks_file is None or not self.tasks_file.exists():
            return None
        s = self.tasks_file.stat()
        return f"{s.st_mtime_ns}:{s.st_size}"

    def sync_from_yaml(self, tasks_file: Path | str | None = None, force: bool = False) -> bool:
        """Rebuild tasks (and board memory) from tasks.yaml. Skips the rebuild if
        the file's content hash matches the last sync, unless ``force``.
        Returns True when the mirror was rebuilt."""
        if tasks_file is not None:
            self.tasks_file = Path(tasks_file)
        if self.tasks_file is None:
            raise ValueError("Store has no tasks_file to sync from")
        stamp = self._file_stamp()
        if stamp is None:
            raise FileNotFoundError(self.tasks_file)
        raw = self.tasks_file.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        if not force and sha == self.get_meta("tasks_sha"):
            self.set_meta("tasks_stamp", stamp)
            return False
        import yaml  # noqa: PLC0415
        data = yaml.safe_load(raw.decode("utf-8")) or {}
        with self.transaction():
            self.sync_from_data(data)
            self.set_meta("tasks_sha", sha)
            self.set_meta("tasks_stamp", stamp)
            self.set_meta("tasks_file", str(self.tasks_file))
        return True

    def sync_from_data(self, data: dict[str, Any]) -> None:
        """Replace the tasks mirror and board memory with ``data`` (a parsed tasks.yaml)."""
        tasks = data.get("tasks") or []
        with self.transaction() as c:
            c.execute("DELETE FROM tasks")
            c.executemany(
                "INSERT INTO tasks(id, position, title, status, owner, branch, suggested_model,"
                " claimed_at, done_at, scope, depends_on, test_paths, data)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [(str(t["id"]), i, _str(t.get("title")), _str(t.get("status")), _str(t.get("owner")),
                  _str(t.get("branch")), _str(t.get("suggested_model")), _str(t.get("claimed_at")),
                  _str(t.get("done_at")), _dump(_list(t.get("scope"))),
                  _dump(_list(t.get("depends_on"))), _dump(_list(t.get("test_paths"))), _dump(t))
                 for i, t in enumerate(tasks)])
            # board memory: replace, but keep local usage counters
            uses = {r["id"]: r["uses"] for r in c.execute("SELECT id, uses FROM memory WHERE origin='board'")}
            c.execute("DELETE FROM memory WHERE origin='board'")
            for entry in data.get("memory") or []:
                if isinstance(entry, dict) and entry.get("id"):
                    self.upsert_memory(entry, origin="board", uses=uses.get(str(entry["id"]), 0))
            c.execute("INSERT INTO meta(key, value) VALUES('tasks_synced_at', ?) "
                      "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (_now(),))

    def ensure_fresh(self) -> bool:
        """Resync if tasks.yaml changed on disk since the last sync (cheap stat check)."""
        if not self.auto_refresh or self.tasks_file is None:
            return False
        stamp = self._file_stamp()
        if stamp is None or stamp == self.get_meta("tasks_stamp"):
            return False
        return self.sync_from_yaml()

    @staticmethod
    def _task(row: sqlite3.Row) -> dict[str, Any]:
        return json.loads(row["data"])

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        self.ensure_fresh()
        row = self.conn.execute("SELECT data FROM tasks WHERE id=?", (task_id,)).fetchone()
        return None if row is None else self._task(row)

    def list_tasks(self, status: str | Iterable[str] | None = None) -> list[dict[str, Any]]:
        """Tasks in tasks.yaml order, optionally filtered by status."""
        self.ensure_fresh()
        if status is None:
            rows = self.conn.execute("SELECT data FROM tasks ORDER BY position")
        else:
            wanted = [status] if isinstance(status, str) else list(status)
            marks = ",".join("?" * len(wanted))
            rows = self.conn.execute(
                f"SELECT data FROM tasks WHERE status IN ({marks}) ORDER BY position", wanted)
        return [self._task(r) for r in rows]

    def eligible_tasks(self) -> list[dict[str, Any]]:
        """todo tasks whose depends_on are all done (same rule as common.dependencies_satisfied)."""
        self.ensure_fresh()
        rows = self.conn.execute("""
            SELECT t.data FROM tasks t
            WHERE t.status = 'todo' AND NOT EXISTS (
                SELECT 1 FROM json_each(t.depends_on) d
                LEFT JOIN tasks dep ON dep.id = d.value
                WHERE dep.id IS NULL OR dep.status IS NOT 'done')
            ORDER BY t.position""")
        return [self._task(r) for r in rows]

    def status_counts(self) -> dict[str, int]:
        self.ensure_fresh()
        return {r[0]: r[1] for r in self.conn.execute(
            "SELECT COALESCE(status, ''), COUNT(*) FROM tasks GROUP BY status")}

    def claim_via_git(self, mutate_fn: Callable[[dict], dict], commit_message: str,
                      push: Callable[..., dict] | None = None) -> dict[str, Any]:
        """Mutate tasks.yaml through scripts/common.py's Git lock + push/retry
        loop (the only path that may write the shared board), then mirror the
        committed result here. ``push`` is injectable for tests."""
        push = push or _common().push_tasks_with_retry
        data = push(mutate_fn, commit_message)
        if self.tasks_file is not None and self.tasks_file.exists():
            self.sync_from_yaml(force=True)
        else:
            self.sync_from_data(data)
        return data

    # -- memory -------------------------------------------------------------

    def upsert_memory(self, entry: dict[str, Any], origin: str = "local", uses: int | None = None) -> None:
        extra = {k: v for k, v in entry.items() if k not in ("id", "text", "paths", "kinds", "source", "at")}
        with self.transaction() as c:
            c.execute(
                "INSERT INTO memory(id, text, paths, kinds, source, at, uses, origin, data)"
                " VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET text=excluded.text,"
                " paths=excluded.paths, kinds=excluded.kinds, source=excluded.source, at=excluded.at,"
                " origin=excluded.origin, data=excluded.data"
                + (", uses=excluded.uses" if uses is not None else ""),
                (str(entry["id"]), str(entry.get("text", "")), _dump(_list(entry.get("paths"))),
                 _dump(_list(entry.get("kinds"))), _str(entry.get("source")), _str(entry.get("at")),
                 uses or 0, origin, _dump(extra)))

    def list_memory(self, origin: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM memory" + (" WHERE origin=?" if origin else "") + " ORDER BY rowid"
        out = []
        for r in self.conn.execute(sql, (origin,) if origin else ()):
            entry = {"id": r["id"], "text": r["text"], "paths": _load(r["paths"], []),
                     "kinds": _load(r["kinds"], []), "source": r["source"], "at": r["at"],
                     "uses": r["uses"], "origin": r["origin"]}
            entry.update(_load(r["data"], {}))
            out.append(entry)
        return out

    def bump_memory_use(self, memory_id: str, by: int = 1) -> None:
        with self.transaction() as c:
            c.execute("UPDATE memory SET uses = uses + ? WHERE id=?", (by, memory_id))

    def delete_memory(self, memory_id: str) -> None:
        with self.transaction() as c:
            c.execute("DELETE FROM memory WHERE id=?", (memory_id,))

    # -- events index -------------------------------------------------------

    def index_event(self, task_id: str, seq: int, ts: str | None = None, kind: str | None = None,
                    file: str | None = None, offset: int | None = None) -> None:
        with self.transaction() as c:
            c.execute("INSERT OR REPLACE INTO events_index(task_id, seq, ts, kind, file, offset)"
                      " VALUES(?,?,?,?,?,?)", (task_id, seq, ts, kind, file, offset))

    def events_after(self, task_id: str, cursor: int = 0, limit: int = 1000) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM events_index WHERE task_id=? AND seq>? ORDER BY seq LIMIT ?",
            (task_id, cursor, limit))
        return [dict(r) for r in rows]

    def last_event_seq(self, task_id: str) -> int:
        row = self.conn.execute("SELECT MAX(seq) FROM events_index WHERE task_id=?", (task_id,)).fetchone()
        return row[0] or 0

    # -- graph index --------------------------------------------------------

    def graph_file_hash(self, path: str) -> str | None:
        row = self.conn.execute("SELECT blob_hash FROM graph_files WHERE path=?", (path,)).fetchone()
        return None if row is None else row[0]

    def graph_files(self) -> dict[str, str]:
        return {r[0]: r[1] for r in self.conn.execute("SELECT path, blob_hash FROM graph_files")}

    def upsert_graph_file(self, path: str, blob_hash: str, nodes: Iterable[dict[str, Any]] = (),
                          edges: Iterable[dict[str, Any]] = ()) -> None:
        """Replace everything indexed for ``path`` atomically. Node dicts need
        ``id``; optional name/kind/line_start/line_end, the rest goes to data.
        Edge dicts need ``src``/``dst``; optional ``kind``."""
        node_keys = ("id", "name", "kind", "line_start", "line_end")
        with self.transaction() as c:
            c.execute("DELETE FROM graph_files WHERE path=?", (path,))  # cascades
            c.execute("INSERT INTO graph_files(path, blob_hash, indexed_at) VALUES(?,?,?)",
                      (path, blob_hash, _now()))
            c.executemany(
                "INSERT OR REPLACE INTO graph_nodes(id, path, name, kind, line_start, line_end, data)"
                " VALUES(?,?,?,?,?,?,?)",
                [(str(n["id"]), path, n.get("name"), n.get("kind"), n.get("line_start"), n.get("line_end"),
                  _dump({k: v for k, v in n.items() if k not in node_keys})) for n in nodes])
            c.executemany(
                "INSERT OR REPLACE INTO graph_edges(src, dst, kind, path) VALUES(?,?,?,?)",
                [(str(e["src"]), str(e["dst"]), e.get("kind") or "", path) for e in edges])

    def remove_graph_file(self, path: str) -> None:
        with self.transaction() as c:
            c.execute("DELETE FROM graph_files WHERE path=?", (path,))

    def _node(self, r: sqlite3.Row) -> dict[str, Any]:
        node = {k: r[k] for k in ("id", "path", "name", "kind", "line_start", "line_end")}
        node.update(_load(r["data"], {}))
        return node

    def graph_nodes(self, path: str | None = None, name: str | None = None) -> list[dict[str, Any]]:
        clauses, args = [], []
        if path is not None:
            clauses.append("path=?"); args.append(path)
        if name is not None:
            clauses.append("name=?"); args.append(name)
        sql = "SELECT * FROM graph_nodes" + (" WHERE " + " AND ".join(clauses) if clauses else "")
        return [self._node(r) for r in self.conn.execute(sql + " ORDER BY path, line_start", args)]

    def graph_edges(self, src: str | None = None, dst: str | None = None) -> list[dict[str, Any]]:
        clauses, args = [], []
        if src is not None:
            clauses.append("src=?"); args.append(src)
        if dst is not None:
            clauses.append("dst=?"); args.append(dst)
        sql = "SELECT src, dst, kind, path FROM graph_edges" + (" WHERE " + " AND ".join(clauses) if clauses else "")
        return [dict(r) for r in self.conn.execute(sql, args)]

    # -- summaries ----------------------------------------------------------

    def set_summary(self, path: str, blob_hash: str, summary: str, model: str | None = None) -> None:
        with self.transaction() as c:
            c.execute("INSERT OR REPLACE INTO summaries(path, blob_hash, summary, model, at) VALUES(?,?,?,?,?)",
                      (path, blob_hash, summary, model, _now()))

    def get_summary(self, path: str, blob_hash: str | None = None) -> str | None:
        """The stored summary; with ``blob_hash``, only if it is still current."""
        row = self.conn.execute("SELECT summary, blob_hash FROM summaries WHERE path=?", (path,)).fetchone()
        if row is None or (blob_hash is not None and row["blob_hash"] != blob_hash):
            return None
        return row["summary"]

    # -- library index ------------------------------------------------------

    def upsert_library(self, entry: dict[str, Any]) -> None:
        keys = ("id", "kind", "title", "stack", "path", "hash")
        with self.transaction() as c:
            c.execute("INSERT OR REPLACE INTO library_index(id, kind, title, stack, path, hash, data)"
                      " VALUES(?,?,?,?,?,?,?)",
                      (str(entry["id"]), entry.get("kind"), entry.get("title"), _dump(_list(entry.get("stack"))),
                       entry.get("path"), entry.get("hash"),
                       _dump({k: v for k, v in entry.items() if k not in keys})))

    def list_library(self, stack: str | None = None, kind: str | None = None) -> list[dict[str, Any]]:
        out = []
        for r in self.conn.execute("SELECT * FROM library_index ORDER BY id"):
            item = {k: r[k] for k in ("id", "kind", "title", "path", "hash")}
            item["stack"] = _load(r["stack"], [])
            item.update(_load(r["data"], {}))
            if stack is not None and stack not in item["stack"]:
                continue
            if kind is not None and item["kind"] != kind:
                continue
            out.append(item)
        return out
