"""Minimal JSON Schema (draft 2020-12) validator in pure Python.

Implements only the subset of keywords the Cauce contract schemas use. Any other
keyword in a schema raises ``UnsupportedKeyword`` instead of being silently
ignored, so a schema can never claim a constraint this validator doesn't check.

Supported: type, enum, const, properties, required, additionalProperties,
items, minItems, maxItems, uniqueItems, minLength, maxLength, pattern, minimum,
maximum, format (date-time only), $ref (local "#/$defs/..."), allOf, anyOf,
oneOf, if/then/else. Annotations ($schema, $id, title, description, ...) are
accepted and ignored.
"""

from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any

ANNOTATIONS = {"$schema", "$id", "$defs", "$comment", "title", "description",
               "default", "examples", "readOnly", "writeOnly", "deprecated"}
ASSERTIONS = {"type", "enum", "const", "properties", "required", "additionalProperties",
              "items", "minItems", "maxItems", "uniqueItems", "minLength", "maxLength",
              "pattern", "minimum", "maximum", "format", "$ref", "allOf", "anyOf", "oneOf",
              "if", "then", "else"}
SUPPORTED = ANNOTATIONS | ASSERTIONS


class UnsupportedKeyword(ValueError):
    """The schema uses a keyword this validator does not implement."""


def _is_type(value: Any, name: str) -> bool:
    if name == "object":
        return isinstance(value, dict)
    if name == "array":
        return isinstance(value, list)
    if name == "string":
        return isinstance(value, str)
    if name == "boolean":
        return isinstance(value, bool)
    if name == "null":
        return value is None
    if name == "integer":
        return (isinstance(value, int) and not isinstance(value, bool)) or (
            isinstance(value, float) and value.is_integer())
    if name == "number":
        if isinstance(value, float):
            return math.isfinite(value)
        return isinstance(value, int) and not isinstance(value, bool)
    raise UnsupportedKeyword(f"unknown type {name!r}")


def _is_datetime(value: str) -> bool:
    # RFC 3339 date-time; Python accepts a trailing "Z" from 3.11 on, normalize anyway.
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(\.\d+)?([Zz]|[+-](?:[01]\d|2[0-3]):[0-5]\d)", value, re.ASCII):
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        return False
    return True


def _json_equal(a: Any, b: Any) -> bool:
    # JSON equality: True != 1, but 1 == 1.0.
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    return a == b


def _ptr(path: str, key: Any) -> str:
    return f"{path}/{str(key).replace('~', '~0').replace('/', '~1')}"


def check_schema(schema: Any, where: str = "#") -> None:
    """Raise UnsupportedKeyword if any (sub)schema uses a keyword we don't implement."""
    if isinstance(schema, bool):
        return
    if not isinstance(schema, dict):
        raise UnsupportedKeyword(f"{where}: schema must be an object or boolean")
    unknown = set(schema) - SUPPORTED
    if unknown:
        raise UnsupportedKeyword(f"{where}: unsupported keyword(s) {sorted(unknown)}")
    if "format" in schema and schema["format"] != "date-time":
        raise UnsupportedKeyword(f"{where}: unsupported format {schema['format']!r}")
    for key in ("properties", "$defs"):
        for name, sub in schema.get(key, {}).items():
            check_schema(sub, f"{where}/{key}/{name}")
    for key in ("items", "additionalProperties", "if", "then", "else"):
        if key in schema and not isinstance(schema[key], bool):
            check_schema(schema[key], f"{where}/{key}")
    for key in ("allOf", "anyOf", "oneOf"):
        for i, sub in enumerate(schema.get(key, [])):
            check_schema(sub, f"{where}/{key}/{i}")


def _resolve(ref: str, root: dict) -> Any:
    if not ref.startswith("#/"):
        raise UnsupportedKeyword(f"only local $ref is supported, got {ref!r}")
    node: Any = root
    for part in ref[2:].split("/"):
        node = node[part.replace("~1", "/").replace("~0", "~")]
    return node


def iter_errors(instance: Any, schema: Any, root: dict | None = None, path: str = ""):
    """Yield human-readable error strings ("<json-pointer>: <message>")."""
    if root is None:
        root = schema
    if schema is True:
        return
    if schema is False:
        yield f"{path or '/'}: not allowed here"
        return
    where = path or "/"

    if "$ref" in schema:
        yield from iter_errors(instance, _resolve(schema["$ref"], root), root, path)

    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_is_type(instance, t) for t in types):
            yield f"{where}: expected {' or '.join(types)}, got {type(instance).__name__}"
            return  # further checks would only add noise

    if "const" in schema and not _json_equal(instance, schema["const"]):
        yield f"{where}: must be {schema['const']!r}"
    if "enum" in schema and not any(_json_equal(instance, e) for e in schema["enum"]):
        yield f"{where}: must be one of {schema['enum']!r}, got {instance!r}"

    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            yield f"{where}: shorter than {schema['minLength']} characters"
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            yield f"{where}: longer than {schema['maxLength']} characters"
        if "pattern" in schema and not re.search(schema["pattern"], instance):
            yield f"{where}: does not match pattern {schema['pattern']!r}"
        if schema.get("format") == "date-time" and not _is_datetime(instance):
            yield f"{where}: not an RFC 3339 date-time: {instance!r}"

    if _is_type(instance, "number"):
        if "minimum" in schema and instance < schema["minimum"]:
            yield f"{where}: must be >= {schema['minimum']}"
        if "maximum" in schema and instance > schema["maximum"]:
            yield f"{where}: must be <= {schema['maximum']}"

    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            yield f"{where}: needs at least {schema['minItems']} item(s)"
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            yield f"{where}: allows at most {schema['maxItems']} item(s)"
        if schema.get("uniqueItems"):
            for i, item in enumerate(instance):
                if any(_json_equal(item, prev) for prev in instance[:i]):
                    yield f"{_ptr(path, i)}: duplicate item {item!r}"
        if "items" in schema:
            for i, item in enumerate(instance):
                yield from iter_errors(item, schema["items"], root, _ptr(path, i))

    if isinstance(instance, dict):
        for name in schema.get("required", []):
            if name not in instance:
                yield f"{where}: missing required field {name!r}"
        props = schema.get("properties", {})
        for name, value in instance.items():
            if name in props:
                yield from iter_errors(value, props[name], root, _ptr(path, name))
            elif "additionalProperties" in schema:
                extra = schema["additionalProperties"]
                if extra is False:
                    yield f"{where}: unknown field {name!r}"
                else:
                    yield from iter_errors(value, extra, root, _ptr(path, name))

    for sub in schema.get("allOf", []):
        yield from iter_errors(instance, sub, root, path)
    if "anyOf" in schema:
        if not any(_valid(instance, sub, root) for sub in schema["anyOf"]):
            # If only one branch accepts this JSON type, its errors are the useful ones.
            fits = [s for s in schema["anyOf"] if _type_fits(instance, s, root)]
            if len(fits) == 1:
                yield from iter_errors(instance, fits[0], root, path)
            else:
                yield f"{where}: does not match any allowed shape"
    if "oneOf" in schema:
        n = sum(_valid(instance, sub, root) for sub in schema["oneOf"])
        if n != 1:
            yield f"{where}: must match exactly one allowed shape (matched {n})"
    if "if" in schema:
        branch = "then" if _valid(instance, schema["if"], root) else "else"
        if branch in schema:
            yield from iter_errors(instance, schema[branch], root, path)


def _type_fits(instance: Any, schema: Any, root: dict) -> bool:
    while isinstance(schema, dict) and "$ref" in schema and "type" not in schema:
        schema = _resolve(schema["$ref"], root)
    if not isinstance(schema, dict) or "type" not in schema:
        return True
    types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
    return any(_is_type(instance, t) for t in types)


def _valid(instance: Any, schema: Any, root: dict) -> bool:
    return next(iter_errors(instance, schema, root, ""), None) is None


def validate(instance: Any, schema: dict) -> list[str]:
    """Return every error (empty list means valid). Checks the schema's keywords first."""
    check_schema(schema)
    return list(iter_errors(instance, schema))
