"""Cauce v3 local state: SQLite (WAL) at orchestration/state/<repo>.db.

    from core.store import Store
    st = Store.open()                       # migrate + rebuild from tasks.yaml
    st.eligible_tasks(); st.get_task("C03")

Git's tasks.yaml stays the shared source of truth and claims still go through
scripts/common.py's lock (``Store.claim_via_git``). See store.py.
"""

from .migrations import LATEST as SCHEMA_VERSION, MIGRATIONS, migrate
from .store import Store, default_db_path, default_tasks_file, file_sha, main_checkout

__all__ = ["Store", "SCHEMA_VERSION", "MIGRATIONS", "migrate", "default_db_path",
           "default_tasks_file", "file_sha", "main_checkout"]
