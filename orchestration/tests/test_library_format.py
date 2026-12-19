"""Tests for the collective library format, validator, index.yaml, and seeded resources (B01)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
ORCH_DIR = Path(__file__).resolve().parents[1]
LIBRARY_DIR = REPO_ROOT / "library"

if str(ORCH_DIR) not in sys.path:
    sys.path.insert(0, str(ORCH_DIR))

from core.contract import EXAMPLES_DIR, validate_next_task  # noqa: E402
from core.store import Store  # noqa: E402


def _load_validator():
    spec = importlib.util.spec_from_file_location(
        "cauce_library_validate", LIBRARY_DIR / "validate.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


libv = _load_validator()


def _write_md(path: Path, meta: dict | str, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(meta, dict):
        fm = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).strip()
    else:
        fm = meta
    path.write_text(f"---\n{fm}\n---\n{body}", encoding="utf-8")
    return path


def _valid_meta(**overrides) -> dict:
    base = {
        "id": "L100",
        "kind": "pattern",
        "stack": ["python", "pytest"],
        "tags": ["testing", "isolation"],
        "source_project": "Cauce",
        "approved_by": "Diego",
        "created": "2026-12-18",
    }
    base.update(overrides)
    return base


# -- Real library/ directory tests -------------------------------------------


def test_real_library_readme_documents_format():
    readme = LIBRARY_DIR / "README.md"
    assert readme.is_file(), "library/README.md must exist"
    text = readme.read_text(encoding="utf-8")
    for field in libv.REQUIRED_FIELDS:
        assert f"`{field}`" in text, f"README.md should document '{field}'"
    for kind in libv.VALID_KINDS:
        assert kind in text, f"README.md should mention kind '{kind}'"
    assert "index.yaml" in text


def test_real_library_validates_and_index_is_fresh():
    resources, errors = libv.validate_library(LIBRARY_DIR, check_index=True)
    assert errors == []
    assert 6 <= len(resources) <= 10, f"expected 6..10 seeded resources, got {len(resources)}"

    kinds = {r["kind"] for r in resources}
    assert kinds == set(libv.VALID_KINDS), f"all kinds should be seeded, got {kinds}"

    sources = {r["source_project"] for r in resources}
    assert {"Cauce", "Exhibit-A", "Concorde", "Bond"} <= sources


def test_real_library_items_satisfy_contract_v1():
    resources, errors = libv.validate_library(LIBRARY_DIR, check_index=True)
    assert errors == []
    sample = json.loads(
        (EXAMPLES_DIR / "next_task" / "valid" / "full.json").read_text(encoding="utf-8")
    )
    sample["library"] = [libv.to_contract_item(r) for r in resources]
    assert validate_next_task(sample) == []


def test_real_library_index_roundtrips_with_store(tmp_path):
    index = yaml.safe_load((LIBRARY_DIR / "index.yaml").read_text(encoding="utf-8"))
    assert index["schema_version"] == libv.INDEX_SCHEMA_VERSION
    assert index["count"] == len(index["resources"])

    tasks_file = tmp_path / "tasks.yaml"
    tasks_file.write_text("tasks: []\nmemory: []\n", encoding="utf-8")
    store = Store.open(tmp_path / "state.db", tasks_file=tasks_file)
    try:
        for entry in index["resources"]:
            store.upsert_library(entry)
        stored = store.list_library()
        assert [x["id"] for x in stored] == [e["id"] for e in index["resources"]]
        py_items = store.list_library(stack="python")
        assert len(py_items) >= 4
        postmortems = store.list_library(kind="postmortem")
        assert len(postmortems) >= 1
    finally:
        store.close()


def test_cli_validates_real_library(capsys):
    rc = libv.main(["--dir", str(LIBRARY_DIR)])
    assert rc == 0
    assert "OK:" in capsys.readouterr().out


# -- Validator & indexer unit tests ------------------------------------------


def test_accepts_h1_title_and_unquoted_yaml_date(tmp_path):
    md = tmp_path / "patterns" / "L100-sample.md"
    md.parent.mkdir(parents=True)
    md.write_text(
        "---\n"
        "id: L100\n"
        "kind: pattern\n"
        "stack: [python]\n"
        "tags: [testing]\n"
        "source_project: Cauce\n"
        "approved_by: Diego\n"
        "created: 2026-12-18\n"
        "---\n"
        "# Sample pattern\n\n"
        "Concrete guidance.\n",
        encoding="utf-8",
    )
    res, errors = libv.parse_resource(md, root=tmp_path)
    assert errors == []
    assert res is not None
    assert res["title"] == "Sample pattern"
    assert res["created"] == "2026-12-18"
    assert res["path"] == "patterns/L100-sample.md"
    assert len(res["hash"]) == 64


def test_accepts_front_matter_title_without_h1(tmp_path):
    md = _write_md(
        tmp_path / "L101.md",
        _valid_meta(id="L101", title="Explicit front matter title"),
        "Body text without H1 heading.\n",
    )
    res, errors = libv.parse_resource(md, root=tmp_path)
    assert errors == []
    assert res is not None
    assert res["title"] == "Explicit front matter title"


@pytest.mark.parametrize("missing_field", libv.REQUIRED_FIELDS)
def test_rejects_missing_required_field(tmp_path, missing_field):
    meta = _valid_meta()
    del meta[missing_field]
    md = _write_md(tmp_path / "bad.md", meta, "# Title\n\nBody.\n")
    res, errors = libv.parse_resource(md, root=tmp_path)
    assert res is None
    assert any(f"missing required field '{missing_field}'" in e for e in errors)


@pytest.mark.parametrize(
    "overrides,expected_substr",
    [
        ({"id": "X001"}, "'id' must match"),
        ({"id": "L12"}, "'id' must match"),
        ({"kind": "snippet"}, "'kind' must be one of"),
        ({"stack": []}, "'stack' must be a non-empty list"),
        ({"stack": ["Python"]}, "'stack[0]' must match"),
        ({"stack": ["python", "python"]}, "duplicate entry 'python'"),
        ({"tags": []}, "'tags' must be a non-empty list"),
        ({"tags": ["Bad Tag"]}, "'tags[0]' must match"),
        ({"tags": ["dup", "dup"]}, "duplicate entry 'dup'"),
        ({"source_project": "   "}, "'source_project' must be a non-empty string"),
        ({"approved_by": ""}, "'approved_by' must be a non-empty string"),
        ({"created": "2026-02-30"}, "'created' must be a valid ISO date"),
        ({"created": "18-12-2026"}, "'created' must be a valid ISO date"),
        ({"extra_key": "nope"}, "unknown front matter field 'extra_key'"),
        ({"title": "   "}, "'title' must be a non-empty string"),
    ],
)
def test_rejects_invalid_front_matter_values(tmp_path, overrides, expected_substr):
    md = _write_md(tmp_path / "bad.md", _valid_meta(**overrides), "# Title\n\nBody.\n")
    res, errors = libv.parse_resource(md, root=tmp_path)
    assert res is None
    assert any(expected_substr in e for e in errors), errors


def test_rejects_missing_front_matter_delimiters(tmp_path):
    no_open = tmp_path / "no_open.md"
    no_open.write_text("# Just markdown\n\nBody.\n", encoding="utf-8")
    _, err1 = libv.parse_resource(no_open, root=tmp_path)
    assert any("opening '---'" in e for e in err1)

    no_close = tmp_path / "no_close.md"
    no_close.write_text("---\nid: L100\n# Forgot closing\n", encoding="utf-8")
    _, err2 = libv.parse_resource(no_close, root=tmp_path)
    assert any("closing '---'" in e for e in err2)


def test_rejects_missing_title_or_empty_body(tmp_path):
    no_title = _write_md(tmp_path / "no_title.md", _valid_meta(), "Body without heading.\n")
    _, err1 = libv.parse_resource(no_title, root=tmp_path)
    assert any("define a title" in e for e in err1)

    empty_body = _write_md(tmp_path / "empty_body.md", _valid_meta(), "# Only a title\n")
    _, err2 = libv.parse_resource(empty_body, root=tmp_path)
    assert any("content beyond the title" in e for e in err2)


def test_rejects_duplicate_ids_and_ignores_proposed_and_readme(tmp_path):
    _write_md(tmp_path / "patterns" / "a.md", _valid_meta(id="L001"), "# A\n\nBody A.\n")
    _write_md(tmp_path / "checklists" / "b.md", _valid_meta(id="L001", kind="checklist"), "# B\n\nBody B.\n")
    # Unapproved drafts under _proposed/ and README.md must be ignored even if invalid.
    (tmp_path / "_proposed").mkdir()
    (tmp_path / "_proposed" / "draft.md").write_text("not valid front matter", encoding="utf-8")
    (tmp_path / "README.md").write_text("# Library docs\n", encoding="utf-8")

    _, errors = libv.validate_library(tmp_path, check_index=False)
    assert any("duplicate resource id 'L001'" in e for e in errors)


def test_index_generation_is_deterministic_and_detects_staleness(tmp_path):
    p1 = _write_md(tmp_path / "patterns" / "L002.md", _valid_meta(id="L002"), "# Two\n\nSecond.\n")
    _write_md(tmp_path / "checklists" / "L001.md", _valid_meta(id="L001", kind="checklist"), "# One\n\nFirst.\n")

    # Missing index.yaml fails check_index=True
    _, missing_errs = libv.validate_library(tmp_path, check_index=True)
    assert any("index.yaml: missing" in e for e in missing_errs)

    # write_index builds sorted, deterministic index.yaml
    idx_path = libv.write_index(tmp_path)
    first_bytes = idx_path.read_bytes()
    libv.write_index(tmp_path)
    assert idx_path.read_bytes() == first_bytes

    resources, errs = libv.validate_library(tmp_path, check_index=True)
    assert errs == []
    assert [r["id"] for r in resources] == ["L001", "L002"]

    # Editing a resource without regenerating index.yaml fails freshness check
    p1.write_text(p1.read_text(encoding="utf-8") + "\nUpdated line.\n", encoding="utf-8")
    _, stale_errs = libv.validate_library(tmp_path, check_index=True)
    assert any("out of sync" in e for e in stale_errs)

    # CLI --write-index fixes it and returns 0
    assert libv.main(["--dir", str(tmp_path), "--write-index"]) == 0
    assert libv.main(["--dir", str(tmp_path)]) == 0


def test_write_index_refuses_invalid_library(tmp_path):
    _write_md(tmp_path / "bad.md", _valid_meta(kind="invalid"), "# Bad\n\nBody.\n")
    with pytest.raises(ValueError, match="Cannot build index.yaml"):
        libv.write_index(tmp_path)
    assert not (tmp_path / "index.yaml").exists()
    assert libv.main(["--dir", str(tmp_path), "--write-index"]) == 1
