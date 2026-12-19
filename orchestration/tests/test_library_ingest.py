"""B02: library retro & approval pipeline (core.library.ingest)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ORCH = Path(__file__).resolve().parents[1]
REPO = ORCH.parent
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))

from core.library import deliver  # noqa: E402
from core.library.ingest import (  # noqa: E402
    PROPOSED_DIRNAME,
    approve_proposal,
    collect_retro_inputs,
    find_proposal,
    list_proposals,
    main as cli_main,
    reject_proposal,
    run_retro,
)
from core.library.ingest.validator import load_validator, split_front_matter  # noqa: E402
from core.store import Store  # noqa: E402


def _write_approved(lib_dir: Path, rid: str = "L001", kind: str = "pattern") -> Path:
    sub = lib_dir / f"{kind}s"
    sub.mkdir(parents=True, exist_ok=True)
    path = sub / f"{rid}-seeded.md"
    path.write_text(
        f"---\nid: {rid}\nkind: {kind}\nstack:\n  - python\ntags:\n  - testing\n"
        f'source_project: Seed\napproved_by: Diego\ncreated: "2026-12-18"\n---\n'
        f"# Seeded resource {rid}\n\nSeeded body content.\n",
        encoding="utf-8",
    )
    return path


def _write_board(path: Path, tasks: list[dict], memory: list[dict] | None = None) -> None:
    data: dict = {"tasks": tasks}
    if memory is not None:
        data["memory"] = memory
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")


@pytest.fixture
def library_dir(tmp_path: Path) -> Path:
    lib = tmp_path / "library"
    lib.mkdir()
    shutil.copy(REPO / "library" / "validate.py", lib / "validate.py")
    _write_approved(lib, "L001", "pattern")
    load_validator(lib).write_index(lib)
    return lib


@pytest.fixture
def sample_store(tmp_path: Path):
    board = tmp_path / "tasks.yaml"
    tasks = [
        {
            "id": "T001",
            "title": "SQLite WAL store migrations",
            "description": "Add WAL SQLite store and versioned migrations",
            "scope": ["orchestration/core/store/store.py", "orchestration/core/store/migrations.py"],
            "depends_on": [],
            "test_paths": ["orchestration/tests/test_store.py"],
            "status": "done",
            "done_at": "2026-12-18T10:00:00+00:00",
            "handoff": {
                "files": ["orchestration/core/store/store.py"],
                "commits": ["feat(store): WAL sqlite mirror"],
                "notes": (
                    "# T001 Handoff\n\nImplemented WAL SQLite store.\n\n"
                    "## Lessons\n"
                    "- Always append new SQLite store migrations at the end of migrations.py instead of editing old ones.\n"
                    "- Use BEGIN IMMEDIATE transactions for SQLite WAL writes under concurrency.\n"
                    "- [human note] transient alert that must be ignored\n"
                ),
            },
        },
        {
            "id": "T002",
            "title": "Avoid Python subpackage shadowing bug",
            "description": "Fix import crash caused by function matching subpackage name",
            "scope": ["orchestration/core/payload/__init__.py"],
            "depends_on": [],
            "test_paths": ["orchestration/tests/test_payload.py"],
            "status": "done",
            "done_at": "2026-12-18T12:00:00+00:00",
            "handoff": {
                "files": ["orchestration/core/payload/__init__.py"],
                "commits": ["fix: avoid subpackage shadow"],
                "notes": (
                    "## Lessons\n"
                    "- Never export a function with the same name as a child subpackage in __init__.py or imports silently break.\n"
                ),
            },
        },
        {
            "id": "T003",
            "title": "Unfinished task still claimed",
            "description": "Should not be collected by retro",
            "scope": ["src/wip.py"],
            "depends_on": [],
            "test_paths": [],
            "status": "claimed",
            "handoff": {
                "notes": "## Lessons\n- WIP lesson from claimed task must not leak into retro.\n",
            },
        },
    ]
    memory = [
        # Duplicate of T001's handoff lesson (should merge, not duplicate, and keep uses=4).
        {
            "id": "M001",
            "text": "Always append new SQLite store migrations at the end of migrations.py instead of editing old ones.",
            "paths": ["orchestration/core/store/migrations.py"],
            "kinds": ["backend"],
            "source": "T001",
            "at": "2026-12-18T10:05:00+00:00",
        },
        # Human lesson with no task_id: should be collected.
        {
            "id": "M002",
            "text": "Always run pytest with -p no:cacheprovider inside ephemeral Docker containers.",
            "paths": ["Dockerfile"],
            "kinds": ["docker"],
            "source": "human",
            "at": "2026-12-18T11:00:00+00:00",
        },
        # Memory pointing at unfinished claimed task T003: should be skipped.
        {
            "id": "M003",
            "text": "Lesson belonging to unfinished task T003.",
            "paths": ["src/wip.py"],
            "kinds": [],
            "source": "T003",
            "at": "2026-12-18T13:00:00+00:00",
        },
    ]
    _write_board(board, tasks, memory)
    st = Store.open(tmp_path / "state.db", tasks_file=board)
    st.bump_memory_use("M001", by=4)
    # Add a local M01 work note (task-private): must be ignored by retro.
    st.upsert_memory(
        {"id": "local-work-1", "text": "Private work note for T001 resume", "task_id": "T001"},
        origin="local",
    )
    yield st
    st.close()


# -- Collection ----------------------------------------------------------------


def test_collect_only_done_tasks_and_deduplicates(sample_store: Store):
    corpus = collect_retro_inputs(sample_store)
    assert [t.task_id for t in corpus.tasks] == ["T001", "T002"]

    texts = [it.text for it in corpus.items]
    assert len(texts) == 4  # 2 from T001 (M001 merged), 1 from T002, 1 human M002
    assert not any("WIP lesson" in t for t in texts)
    assert not any("unfinished task T003" in t for t in texts)
    assert not any("Private work note" in t for t in texts)
    assert not any("[human note]" in t for t in texts)

    # Merged M001 item keeps memory_id and usage count.
    merged = next(it for it in corpus.items if "migrations.py" in it.text)
    assert merged.memory_id == "M001"
    assert merged.uses == 4
    assert merged.task_id == "T001"


def test_collect_filters_by_task_ids_and_since(sample_store: Store):
    by_task = collect_retro_inputs(sample_store, task_ids=["T002"])
    assert [t.task_id for t in by_task.tasks] == ["T002"]
    assert len(by_task.items) == 1
    assert "subpackage" in by_task.items[0].text

    by_since = collect_retro_inputs(sample_store, since="2026-12-18T11:30:00+00:00")
    assert [t.task_id for t in by_since.tasks] == ["T002"]
    assert all("migrations.py" not in it.text for it in by_since.items)


def test_collect_uses_substantive_handoff_without_lessons_heading(tmp_path: Path):
    board = tmp_path / "tasks.yaml"
    _write_board(
        board,
        [
            {
                "id": "T010",
                "title": "SSE dashboard live feed",
                "scope": ["orchestration/boss-dashboard/app.py"],
                "status": "done",
                "done_at": "2026-12-18",
                "handoff": {
                    "notes": "Stream task events over SSE with cursor replay so reconnecting browsers never miss updates.",
                    "files": ["orchestration/boss-dashboard/app.py"],
                },
            }
        ],
    )
    with Store.open(tmp_path / "s.db", tasks_file=board) as st:
        corpus = collect_retro_inputs(st)
    assert len(corpus.items) == 1
    assert "SSE" in corpus.items[0].text


# -- Retro proposals & auto mode -----------------------------------------------


def test_retro_proposes_only_in_proposed_and_keeps_library_valid(
    sample_store: Store, library_dir: Path
):
    index_before = (library_dir / "index.yaml").read_text(encoding="utf-8")

    result = run_retro(sample_store, library_dir, auto=True, source_project="Cauce", created="2026-12-18")
    assert result["mode"] == "auto"
    assert result["auto_approved"] is False
    assert result["tasks_scanned"] == 2
    assert len(result["proposed"]) >= 2

    # Approved library & index.yaml must be untouched and still valid.
    assert (library_dir / "index.yaml").read_text(encoding="utf-8") == index_before
    validator = load_validator(library_dir)
    resources, errors = validator.validate_library(library_dir, check_index=True)
    assert errors == []
    assert [r["id"] for r in resources] == ["L001"]

    # Every proposed file lives inside _proposed/ with Pnnn IDs and empty approved_by.
    proposed_files = sorted((library_dir / PROPOSED_DIRNAME).glob("*.md"))
    assert len(proposed_files) == len(result["proposed"])
    for pfile in proposed_files:
        meta, body = split_front_matter(pfile.read_text(encoding="utf-8"))
        assert meta["id"].startswith("P")
        assert meta["status"] == "proposed"
        assert meta["approved_by"] == ""
        assert meta["created"] == "2026-12-18"
        assert meta["source_project"] == "Cauce"
        assert body.startswith("# ")

    # Idempotent: running retro again produces no duplicates.
    second = run_retro(sample_store, library_dir, auto=True, source_project="Cauce")
    assert second["proposed"] == []
    assert len(second["skipped"]) == len(result["proposed"])


def test_retro_dry_run_and_max_proposals(sample_store: Store, library_dir: Path):
    dry = run_retro(sample_store, library_dir, dry_run=True, max_proposals=1)
    assert len(dry["proposed"]) == 1
    assert dry["proposed"][0]["written"] is False
    assert not (library_dir / PROPOSED_DIRNAME).exists()


def test_retro_empty_board(tmp_path: Path, library_dir: Path):
    board = tmp_path / "empty.yaml"
    _write_board(board, [])
    with Store.open(tmp_path / "empty.db", tasks_file=board) as st:
        res = run_retro(st, library_dir, auto=True)
    assert res["proposed"] == []
    assert res["tasks_scanned"] == 0
    assert not (library_dir / PROPOSED_DIRNAME).exists()


def test_retro_custom_synthesizer(sample_store: Store, library_dir: Path):
    def fake_synth(draft: dict) -> dict:
        return {
            "title": "Curated: " + draft["title"],
            "body": "# Curated: " + draft["title"] + "\n\nCurated concise guidance.\n",
        }

    res = run_retro(sample_store, library_dir, max_proposals=1, synthesizer=fake_synth)
    assert len(res["proposed"]) == 1
    assert res["proposed"][0]["title"].startswith("Curated: ")
    text = Path(res["proposed"][0]["path"]).read_text(encoding="utf-8")
    assert "Curated concise guidance." in text


# -- Approval, validation, rollback, auto guard --------------------------------


def test_approve_moves_validates_regenerates_index_and_syncs_store(
    sample_store: Store, library_dir: Path
):
    retro = run_retro(sample_store, library_dir, auto=True, source_project="Cauce", created="2026-12-18")
    pid = retro["proposed"][0]["id"]
    src = Path(retro["proposed"][0]["path"])
    assert src.is_file()

    approved = approve_proposal(library_dir, pid, approved_by="Diego", store=sample_store)
    assert approved["proposal_id"] == pid
    assert approved["id"] == "L002"
    assert approved["approved_by"] == "Diego"
    assert approved["resource_count"] == 2
    assert not src.exists()
    dest = Path(approved["dest_path"])
    assert dest.is_file()
    assert dest.parent == library_dir / f"{approved['kind']}s"

    # Draft front matter keys and boilerplate callout must be stripped.
    raw = dest.read_text(encoding="utf-8")
    assert "status: proposed" not in raw
    assert "fingerprint:" not in raw
    assert "Borrador propuesto por `cauce retro`" not in raw
    assert 'created: "2026-12-18"' in raw

    # Library and index.yaml validate cleanly via B01's validator.
    validator = load_validator(library_dir)
    resources, errors = validator.validate_library(library_dir, check_index=True)
    assert errors == []
    assert [r["id"] for r in resources] == ["L001", "L002"]

    # Contract v1.0 projection and B03 delivery work on the newly approved resource.
    new_res = next(r for r in resources if r["id"] == "L002")
    item = validator.to_contract_item(new_res)
    assert set(item) == {"id", "kind", "title", "body", "stack"}
    delivered = deliver.deliver(library_dir.parent, stack=new_res["stack"])
    assert any(d["id"] == "L002" for d in delivered)

    # Store's library_index table is synced.
    stored = sample_store.list_library()
    assert any(e["id"] == "L002" and e["hash"] == approved["hash"] for e in stored)

    # Re-running retro does NOT re-propose the already-approved resource.
    after_retro = run_retro(sample_store, library_dir, auto=True, source_project="Cauce")
    assert after_retro["proposed"] == []


def test_auto_mode_blocks_approve_and_reject(sample_store: Store, library_dir: Path):
    retro = run_retro(sample_store, library_dir, auto=True)
    pid = retro["proposed"][0]["id"]
    src = Path(retro["proposed"][0]["path"])

    with pytest.raises(PermissionError, match="auto mode"):
        approve_proposal(library_dir, pid, approved_by="Diego", auto=True)
    with pytest.raises(PermissionError, match="auto mode"):
        reject_proposal(library_dir, pid, auto=True)
    assert src.is_file()


def test_approve_handles_unquoted_yaml_date_and_handcrafted_lnnn(library_dir: Path):
    proposed_dir = library_dir / PROPOSED_DIRNAME
    proposed_dir.mkdir(parents=True, exist_ok=True)
    # Unquoted YAML date (PyYAML parses as datetime.date) + explicit unused L050.
    draft = proposed_dir / "L050-custom-checklist.md"
    draft.write_text(
        "---\nid: L050\nkind: checklist\nstack:\n  - python\ntags:\n  - workflow\n"
        "source_project: Cauce\napproved_by: PENDING\ncreated: 2026-12-18\n---\n"
        "# Checklist manual\n\n- Verificar scope antes de commit.\n",
        encoding="utf-8",
    )

    approved = approve_proposal(library_dir, "L050", approved_by="Diego")
    assert approved["id"] == "L050"
    assert approved["created"] == "2026-12-18"
    assert not draft.exists()
    assert Path(approved["dest_path"]).parent == library_dir / "checklists"
    _, errors = load_validator(library_dir).validate_library(library_dir, check_index=True)
    assert errors == []


def test_approve_rejects_invalid_draft_without_modifying_files(library_dir: Path):
    proposed_dir = library_dir / PROPOSED_DIRNAME
    proposed_dir.mkdir(parents=True, exist_ok=True)
    bad = proposed_dir / "P001-bad.md"
    bad.write_text(
        "---\nid: P001\nkind: invalid_kind\nstack:\n  - python\ntags:\n  - testing\n"
        'source_project: Cauce\napproved_by: ""\ncreated: "2026-12-18"\n---\n'
        "# Broken draft\n\nBody.\n",
        encoding="utf-8",
    )
    index_before = (library_dir / "index.yaml").read_text(encoding="utf-8")

    with pytest.raises(ValueError, match="Cannot approve invalid proposal"):
        approve_proposal(library_dir, "P001", approved_by="Diego")

    assert bad.is_file()
    assert (library_dir / "index.yaml").read_text(encoding="utf-8") == index_before


def test_approve_rolls_back_if_library_index_rebuild_fails(sample_store: Store, library_dir: Path):
    retro = run_retro(sample_store, library_dir, max_proposals=1)
    pid = retro["proposed"][0]["id"]
    src = Path(retro["proposed"][0]["path"])
    # Corrupt an unrelated approved file so write_index fails after move.
    broken = library_dir / "patterns" / "L999-broken.md"
    broken.write_text("no front matter at all", encoding="utf-8")

    with pytest.raises(ValueError, match="Cannot build index.yaml"):
        approve_proposal(library_dir, pid, approved_by="Diego")

    # Draft must be restored and destination rolled back.
    assert src.is_file()
    assert not list((library_dir / "patterns").glob("L002-*.md"))
    assert not list((library_dir / "postmortems").glob("L002-*.md"))
    broken.unlink()


def test_approve_validates_target_id_and_missing_proposal(library_dir: Path, sample_store: Store):
    retro = run_retro(sample_store, library_dir, max_proposals=1)
    pid = retro["proposed"][0]["id"]

    with pytest.raises(ValueError, match="already exists"):
        approve_proposal(library_dir, pid, approved_by="Diego", target_id="L001")
    with pytest.raises(ValueError, match="must match"):
        approve_proposal(library_dir, pid, approved_by="Diego", target_id="BAD")
    with pytest.raises(ValueError, match="invalid approved_by"):
        approve_proposal(library_dir, pid, approved_by="  ")
    with pytest.raises(FileNotFoundError):
        approve_proposal(library_dir, "P999", approved_by="Diego")


def test_list_find_and_reject_proposals(sample_store: Store, library_dir: Path):
    assert list_proposals(library_dir) == []
    retro = run_retro(sample_store, library_dir, max_proposals=2)
    listed = list_proposals(library_dir)
    assert [p["id"] for p in listed] == [p["id"] for p in retro["proposed"]]

    pid = listed[0]["id"]
    found = find_proposal(library_dir, pid)
    assert found.is_file()
    assert find_proposal(library_dir, pid.lower()) == found
    assert find_proposal(library_dir, found.name) == found

    rej = reject_proposal(library_dir, pid)
    assert rej["rejected"] is True
    assert not found.exists()
    assert len(list_proposals(library_dir)) == len(listed) - 1


def test_fallback_validator_when_library_dir_has_no_validate_py(tmp_path: Path, sample_store: Store):
    bare_lib = tmp_path / "bare-library"
    bare_lib.mkdir()
    retro = run_retro(sample_store, bare_lib, max_proposals=1)
    assert len(retro["proposed"]) == 1
    approved = approve_proposal(bare_lib, retro["proposed"][0]["id"], approved_by="Diego")
    assert approved["id"] == "L001"
    assert (bare_lib / "index.yaml").is_file()


# -- CLI (in-process & python -m core.library.ingest subprocess) ---------------


def test_cli_retro_list_approve_and_auto_guard_subprocess(tmp_path: Path):
    lib = tmp_path / "library"
    lib.mkdir()
    shutil.copy(REPO / "library" / "validate.py", lib / "validate.py")
    _write_approved(lib, "L001", "checklist")
    load_validator(lib).write_index(lib)

    board = tmp_path / "tasks.yaml"
    db = tmp_path / "state.db"
    _write_board(
        board,
        [
            {
                "id": "T020",
                "title": "Deterministic YAML index generation",
                "scope": ["library/validate.py"],
                "status": "done",
                "done_at": "2026-12-18T15:00:00+00:00",
                "handoff": {
                    "files": ["library/validate.py"],
                    "notes": (
                        "## Lessons\n"
                        "- PyYAML parses unquoted ISO dates as datetime.date; normalize to YYYY-MM-DD strings.\n"
                    ),
                },
            }
        ],
    )

    def run_cli(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "core.library.ingest", *args],
            cwd=ORCH,
            capture_output=True,
            text=True,
        )

    # 1. retro --auto only proposes in _proposed/.
    r_retro = run_cli(
        "retro",
        "--auto",
        "--library-dir",
        str(lib),
        "--db",
        str(db),
        "--tasks-file",
        str(board),
        "--project",
        "Cauce",
        "--json",
    )
    assert r_retro.returncode == 0, r_retro.stderr
    retro_data = json.loads(r_retro.stdout)
    assert retro_data["mode"] == "auto"
    assert retro_data["auto_approved"] is False
    assert len(retro_data["proposed"]) == 1
    pid = retro_data["proposed"][0]["id"]

    # 2. list shows the pending proposal.
    r_list = run_cli("list", "--library-dir", str(lib), "--json")
    assert r_list.returncode == 0, r_list.stderr
    list_data = json.loads(r_list.stdout)
    assert list_data["count"] == 1
    assert list_data["proposals"][0]["id"] == pid

    # 3. approve --auto MUST fail (auto mode only proposes).
    r_auto_approve = run_cli("approve", pid, "--auto", "--library-dir", str(lib), "--json")
    assert r_auto_approve.returncode != 0
    assert "auto mode" in r_auto_approve.stdout.lower()

    # 4. Human approve moves proposal into library/, updates index.yaml & store.
    r_approve = run_cli(
        "approve",
        pid,
        "--approved-by",
        "Diego",
        "--library-dir",
        str(lib),
        "--db",
        str(db),
        "--json",
    )
    assert r_approve.returncode == 0, r_approve.stderr
    approve_data = json.loads(r_approve.stdout)
    assert approve_data["id"] == "L002"
    assert approve_data["resource_count"] == 2
    assert Path(approve_data["dest_path"]).is_file()

    # 5. External validate.py CLI confirms the library + index.yaml are valid.
    r_val = subprocess.run(
        [sys.executable, str(lib / "validate.py"), "--dir", str(lib)],
        capture_output=True,
        text=True,
    )
    assert r_val.returncode == 0, r_val.stderr

    # 6. In-process CLI rejects missing proposal cleanly with exit code 1.
    assert cli_main(["approve", "P999", "--library-dir", str(lib), "--no-store"]) == 1
