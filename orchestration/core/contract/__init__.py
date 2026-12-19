"""Cauce task contract v1: JSON Schemas for next_task's payload and finish's input.

    from core.contract import validate_next_task, validate_finish, canonical_order
    errors = validate_finish(result)          # [] when valid
    payload = canonical_order(payload, "next_task")  # stable key order for caching

Pure Python, no dependencies. See CONTRACT.md next to this file.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from .validator import UnsupportedKeyword, check_schema, validate

SCHEMA_VERSION = "1.0"
CONTRACT_DIR = Path(__file__).resolve().parent
EXAMPLES_DIR = CONTRACT_DIR / "examples"
SCHEMA_NAMES = ("next_task", "finish")

__all__ = ["SCHEMA_VERSION", "SCHEMA_NAMES", "ContractError", "UnsupportedKeyword",
           "load_schema", "validate", "validate_next_task", "validate_finish",
           "assert_valid", "canonical_order"]


class ContractError(ValueError):
    """A payload does not satisfy the contract. ``errors`` holds every problem found."""

    def __init__(self, name: str, errors: list[str]):
        self.name = name
        self.errors = errors
        super().__init__(f"invalid {name} payload:\n  " + "\n  ".join(errors))


@lru_cache(maxsize=None)
def _load(name: str) -> str:
    if name not in SCHEMA_NAMES:
        raise KeyError(f"unknown contract schema {name!r}; expected one of {SCHEMA_NAMES}")
    text = (CONTRACT_DIR / f"{name}.schema.json").read_text(encoding="utf-8")
    check_schema(json.loads(text))
    return text


def load_schema(name: str) -> dict:
    """Return a fresh copy of the schema ("next_task" or "finish")."""
    return json.loads(_load(name))


def validate_next_task(payload: Any) -> list[str]:
    return validate(payload, load_schema("next_task"))


def validate_finish(result: Any) -> list[str]:
    return validate(result, load_schema("finish"))


def assert_valid(payload: Any, name: str) -> None:
    """Raise ContractError listing every problem if ``payload`` does not match schema ``name``."""
    errors = validate(payload, load_schema(name))
    if errors:
        raise ContractError(name, errors)


def canonical_order(payload: Any, name: str) -> Any:
    """Return a copy of ``payload`` with object keys in schema order (stable fields first).

    Keys the schema doesn't declare keep their relative order and go last. Values are
    untouched, so the result validates exactly like the input.
    """
    schema = load_schema(name)
    return _order(payload, schema, schema)


def _order(value: Any, schema: Any, root: dict) -> Any:
    schema = _deref(schema, root)
    if isinstance(value, list):
        item_schema = schema.get("items", {}) if isinstance(schema, dict) else {}
        return [_order(v, item_schema, root) for v in value]
    if not isinstance(value, dict):
        return value
    props = _object_props(schema, value, root)
    ordered = {k: _order(value[k], props[k], root) for k in props if k in value}
    ordered.update({k: v for k, v in value.items() if k not in props})
    return ordered


def _deref(schema: Any, root: dict) -> Any:
    while isinstance(schema, dict) and "$ref" in schema:
        node: Any = root
        for part in schema["$ref"][2:].split("/"):
            node = node[part]
        schema = node
    return schema


def _object_props(schema: Any, value: dict, root: dict) -> dict:
    """Declared properties for an object, looking through allOf/anyOf/oneOf branches."""
    if not isinstance(schema, dict):
        return {}
    props = dict(schema.get("properties", {}))
    for key in ("allOf", "anyOf", "oneOf"):
        for sub in schema.get(key, []):
            sub = _deref(sub, root)
            if isinstance(sub, dict) and sub.get("type") in (None, "object"):
                for k, v in _object_props(sub, value, root).items():
                    props.setdefault(k, v)
    return props
