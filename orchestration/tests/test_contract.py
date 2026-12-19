"""Contract v1 (C01): schemas, the pure-Python validator and the examples."""

import json
import sys
from pathlib import Path

import pytest

ORCH = Path(__file__).resolve().parents[1]
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))

from core.contract import (  # noqa: E402
    EXAMPLES_DIR, SCHEMA_NAMES, SCHEMA_VERSION, ContractError, UnsupportedKeyword,
    assert_valid, canonical_order, load_schema, validate, validate_finish, validate_next_task,
)
from core.contract.validator import check_schema  # noqa: E402

VALIDATORS = {"next_task": validate_next_task, "finish": validate_finish}


def examples(name, kind):
    files = sorted((EXAMPLES_DIR / name / kind).glob("*.json"))
    assert files, f"no {kind} examples for {name}"
    return [pytest.param(f, id=f"{name}/{kind}/{f.stem}") for f in files]


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


# Every invalid example must fail for the reason its name says, not some incidental one.
EXPECTED = {
    "next_task/wrong_version": "/schema_version: must be '1.0'",
    "next_task/missing_claim": "missing required field 'claim'",
    "next_task/empty_scope": "/task/scope: needs at least 1",
    "next_task/scope_not_list": "/task/scope: expected array",
    "next_task/unknown_task_field": "/task: unknown field 'priority'",
    "next_task/bad_claimed_at": "/claim/claimed_at: not an RFC 3339",
    "next_task/branch_not_task": "/claim/branch: does not match",
    "next_task/graph_without_commit": "/context/graph: missing required field 'index_commit'",
    "next_task/library_item_without_body": "/library/0: missing required field 'body'",
    "next_task/network_not_bool": "/task/permissions/network: expected boolean",
    "finish/unknown_status": "/status: must be one of",
    "finish/needs_split_without_subtasks": "/subtasks_proposed: needs at least 1",
    "finish/missing_usage": "missing required field 'usage'",
    "finish/negative_tokens": "/usage/input_tokens: must be >= 0",
    "finish/bool_as_tokens": "/usage/output_tokens: expected integer",
    "finish/passed_without_running": "/tests/passed: expected null",
    "finish/empty_summary": "/summary: shorter than 1",
    "finish/version_as_number": "/schema_version: must be '1.0'",
    "finish/subtask_without_scope": "/subtasks_proposed/0/scope: needs at least 1",
    "finish/unknown_field": "/: unknown field 'notes'",
}


@pytest.mark.parametrize("name", SCHEMA_NAMES)
def test_schema_is_draft_2020_12_and_versioned(name):
    schema = load_schema(name)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["properties"]["schema_version"] == {"const": SCHEMA_VERSION} == {"const": "1.0"}
    assert schema["additionalProperties"] is False
    check_schema(schema)  # only keywords the validator really enforces


def test_next_task_stable_fields_first():
    keys = list(load_schema("next_task")["properties"])
    assert keys == ["schema_version", "rules", "project_memory", "library", "task", "context", "claim"]


def test_next_task_has_graph_and_library_fields():
    defs = load_schema("next_task")["$defs"]
    assert set(defs["graph"]["properties"]) == {"index_commit", "slice", "impact", "modules"}
    assert set(defs["library_item"]["required"]) == {"id", "kind", "title", "body"}
    assert {"permissions", "budget", "suggested_model"} <= set(defs["task"]["properties"])


def test_finish_status_values():
    assert load_schema("finish")["properties"]["status"]["enum"] == ["done", "failed", "blocked", "needs_split"]


@pytest.mark.parametrize("path", examples("next_task", "valid") + examples("finish", "valid"))
def test_valid_examples_pass(path):
    name = path.parent.parent.name
    assert VALIDATORS[name](load(path)) == []
    assert_valid(load(path), name)


@pytest.mark.parametrize("path", examples("next_task", "invalid") + examples("finish", "invalid"))
def test_invalid_examples_fail_for_the_named_reason(path):
    name = path.parent.parent.name
    key = f"{name}/{path.stem}"
    assert key in EXPECTED, f"add the expected error for new example {key}"
    errors = VALIDATORS[name](load(path))
    assert errors, f"{key} should be invalid"
    assert any(EXPECTED[key] in e for e in errors), errors
    with pytest.raises(ContractError) as exc:
        assert_valid(load(path), name)
    assert exc.value.errors == errors


def test_validator_reports_every_error_at_once():
    result = load(EXAMPLES_DIR / "finish/valid/done.json")
    result["status"] = "nope"
    result["usage"]["input_tokens"] = "many"
    del result["summary"]
    errors = validate_finish(result)
    assert len(errors) == 3, errors


def test_validator_rejects_unsupported_keywords():
    with pytest.raises(UnsupportedKeyword):
        validate({}, {"type": "object", "patternProperties": {}})
    with pytest.raises(UnsupportedKeyword):
        validate("x", {"type": "string", "format": "email"})


def test_validator_type_semantics():
    assert validate(True, {"type": "integer"})  # bool is not an integer in JSON
    assert validate(3.0, {"type": "integer"}) == []
    assert validate(1, {"const": True})
    assert validate(None, {"type": ["string", "null"]}) == []
    assert validate("2026-12-18T10:00:00+25:00", {"type": "string", "format": "date-time"})
    assert validate("2026-02-30T10:00:00Z", {"type": "string", "format": "date-time"})
    assert validate(["a", "a"], {"type": "array", "uniqueItems": True})
    assert validate(1, {"oneOf": [{"type": "integer"}, {"type": "number"}]})


def test_canonical_order_puts_stable_fields_first_and_keeps_values():
    payload = load(EXAMPLES_DIR / "next_task/valid/full.json")
    shuffled = dict(reversed(list(payload.items())))
    shuffled["task"] = dict(reversed(list(payload["task"].items())))
    shuffled["context"]["graph"] = dict(reversed(list(payload["context"]["graph"].items())))
    ordered = canonical_order(shuffled, "next_task")
    assert list(ordered) == list(load_schema("next_task")["properties"])
    assert list(ordered["task"])[:4] == ["id", "title", "description", "scope"]
    assert list(ordered["context"]["graph"]) == ["index_commit", "slice", "impact", "modules"]
    assert ordered == payload
    assert json.dumps(ordered) == json.dumps(canonical_order(payload, "next_task"))


def test_load_schema_returns_a_copy_and_rejects_unknown_names():
    load_schema("finish")["title"] = "mutated"
    assert load_schema("finish")["title"] != "mutated"
    with pytest.raises(KeyError):
        load_schema("board")
