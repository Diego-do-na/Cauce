"""Versioned schema migrations for the Cauce v3 local store.

Each entry in MIGRATIONS is (version, sql). The DB's ``PRAGMA user_version``
records the last applied one; ``migrate()`` applies the rest in order, each in
its own transaction. Never edit a released migration: append a new one.
"""

from __future__ import annotations

import sqlite3

MIGRATIONS: list[tuple[int, str]] = [
    (1, """
    CREATE TABLE meta (
        key   TEXT PRIMARY KEY,
        value TEXT
    );

    -- Mirror of tasks.yaml. `data` is the full task dict as JSON (lossless);
    -- the other columns are denormalized for queries.
    CREATE TABLE tasks (
        id              TEXT PRIMARY KEY,
        position        INTEGER NOT NULL,
        title           TEXT,
        status          TEXT,
        owner           TEXT,
        branch          TEXT,
        suggested_model TEXT,
        claimed_at      TEXT,
        done_at         TEXT,
        scope           TEXT NOT NULL DEFAULT '[]',
        depends_on      TEXT NOT NULL DEFAULT '[]',
        test_paths      TEXT NOT NULL DEFAULT '[]',
        data            TEXT NOT NULL
    );
    CREATE INDEX tasks_status ON tasks(status);

    -- Index over the per-task JSONL event logs (the logs themselves are C05's).
    CREATE TABLE events_index (
        task_id TEXT NOT NULL,
        seq     INTEGER NOT NULL,
        ts      TEXT,
        kind    TEXT,
        file    TEXT,
        offset  INTEGER,
        PRIMARY KEY (task_id, seq)
    );

    -- Shared memory. origin='board' rows mirror tasks.yaml's `memory:` list and
    -- are replaced on every rebuild; origin='local' rows only live here.
    CREATE TABLE memory (
        id      TEXT PRIMARY KEY,
        text    TEXT NOT NULL,
        paths   TEXT NOT NULL DEFAULT '[]',
        kinds   TEXT NOT NULL DEFAULT '[]',
        source  TEXT,
        at      TEXT,
        uses    INTEGER NOT NULL DEFAULT 0,
        origin  TEXT NOT NULL DEFAULT 'local',
        data    TEXT NOT NULL DEFAULT '{}'
    );

    CREATE TABLE graph_files (
        path       TEXT PRIMARY KEY,
        blob_hash  TEXT NOT NULL,
        indexed_at TEXT
    );

    CREATE TABLE graph_nodes (
        id    TEXT PRIMARY KEY,
        path  TEXT NOT NULL REFERENCES graph_files(path) ON DELETE CASCADE,
        name  TEXT,
        kind  TEXT,
        line_start INTEGER,
        line_end   INTEGER,
        data  TEXT NOT NULL DEFAULT '{}'
    );
    CREATE INDEX graph_nodes_path ON graph_nodes(path);
    CREATE INDEX graph_nodes_name ON graph_nodes(name);

    -- `path` is the file the edge was extracted from, so reindexing a file
    -- replaces exactly its own edges.
    CREATE TABLE graph_edges (
        src  TEXT NOT NULL,
        dst  TEXT NOT NULL,
        kind TEXT NOT NULL DEFAULT '',
        path TEXT NOT NULL REFERENCES graph_files(path) ON DELETE CASCADE,
        PRIMARY KEY (src, dst, kind)
    );
    CREATE INDEX graph_edges_dst ON graph_edges(dst);
    CREATE INDEX graph_edges_path ON graph_edges(path);

    CREATE TABLE summaries (
        path      TEXT PRIMARY KEY,
        blob_hash TEXT NOT NULL,
        summary   TEXT NOT NULL,
        model     TEXT,
        at        TEXT
    );

    CREATE TABLE library_index (
        id     TEXT PRIMARY KEY,
        kind   TEXT,
        title  TEXT,
        stack  TEXT NOT NULL DEFAULT '[]',
        path   TEXT,
        hash   TEXT,
        data   TEXT NOT NULL DEFAULT '{}'
    );
    """),
]

LATEST = MIGRATIONS[-1][0]


def current_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def migrate(conn: sqlite3.Connection) -> int:
    """Apply every pending migration. Returns the resulting version."""
    version = current_version(conn)
    if version > LATEST:
        raise RuntimeError(f"store schema v{version} is newer than this code (v{LATEST})")
    for number, sql in MIGRATIONS:
        if number <= version:
            continue
        # executescript commits any open transaction first; wrap explicitly so a
        # failing migration leaves the DB at the previous version.
        try:
            conn.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version = {int(number)};\nCOMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        version = number
    return version
