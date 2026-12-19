#!/usr/bin/env python3
"""Format validator and index.yaml generator for the collective Cauce library.

Self-contained (Python stdlib + PyYAML) so ``library/`` can live at the repo
root or in a standalone ``cauce-library`` repository without depending on
``orchestration/``.

Usage:
    python library/validate.py                # validate resources + index.yaml
    python library/validate.py --write-index  # validate resources and regenerate index.yaml
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import re
import sys
from pathlib import Path
from typing import Any

import yaml

INDEX_SCHEMA_VERSION = "1.0"
VALID_KINDS: tuple[str, ...] = ("checklist", "pattern", "template", "postmortem")
REQUIRED_FIELDS: tuple[str, ...] = (
    "id",
    "kind",
    "stack",
    "tags",
    "source_project",
    "approved_by",
    "created",
)
OPTIONAL_FIELDS: tuple[str, ...] = ("title",)
ALLOWED_FIELDS: frozenset[str] = frozenset(REQUIRED_FIELDS + OPTIONAL_FIELDS)

ID_RE = re.compile(r"^L[0-9]{3,}$")
STACK_RE = re.compile(r"^[a-z0-9][a-z0-9._+-]*$")
TAG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
H1_RE = re.compile(r"^\s*#\s+(.+?)\s*$", re.MULTILINE)


def _split_front_matter(text: str) -> tuple[str | None, str, list[str]]:
    """Split leading YAML front matter (``---`` ... ``---``) from Markdown body."""
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return None, text, ["missing YAML front matter opening '---' on line 1"]
    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return None, text, ["missing closing '---' for YAML front matter"]
    fm_text = "".join(lines[1:end_idx])
    body = "".join(lines[end_idx + 1 :]).lstrip("\r\n")
    return fm_text, body, []


def _extract_h1(body: str) -> str | None:
    match = H1_RE.search(body)
    return match.group(1).strip() if match else None


def _strip_leading_h1(body: str) -> str:
    lines = body.splitlines()
    if lines and H1_RE.match(lines[0]):
        return "\n".join(lines[1:]).strip()
    return body.strip()


def _normalize_date(value: Any) -> str | None:
    """Validate an ISO YYYY-MM-DD date (string or datetime.date, not datetime)."""
    if isinstance(value, _dt.datetime):
        return None
    if isinstance(value, _dt.date):
        return value.isoformat()
    if isinstance(value, str) and DATE_RE.match(value):
        try:
            _dt.date.fromisoformat(value)
        except ValueError:
            return None
        return value
    return None


def _validate_slug_list(
    value: Any, field: str, pattern: re.Pattern[str], source: str
) -> list[str]:
    errors: list[str] = []
    if not isinstance(value, list) or len(value) == 0:
        return [f"{source}: '{field}' must be a non-empty list of strings"]
    seen: set[str] = set()
    for i, item in enumerate(value):
        if not isinstance(item, str) or not pattern.match(item):
            errors.append(
                f"{source}: '{field}[{i}]' must match {pattern.pattern!r}, got {item!r}"
            )
            continue
        if item in seen:
            errors.append(f"{source}: '{field}' contains duplicate entry {item!r}")
        seen.add(item)
    return errors


def validate_resource(
    meta: dict[str, Any], body: str, source: str = "<resource>"
) -> list[str]:
    """Validate parsed front matter and Markdown body for a single resource."""
    errors: list[str] = []
    if not isinstance(meta, dict):
        return [f"{source}: front matter must be a YAML mapping"]

    for key in REQUIRED_FIELDS:
        if key not in meta:
            errors.append(f"{source}: missing required field '{key}'")

    unknown = sorted(set(meta.keys()) - ALLOWED_FIELDS)
    for key in unknown:
        errors.append(f"{source}: unknown front matter field '{key}'")

    if "id" in meta:
        rid = meta["id"]
        if not isinstance(rid, str) or not ID_RE.match(rid):
            errors.append(
                f"{source}: 'id' must match {ID_RE.pattern!r} (e.g. L001), got {rid!r}"
            )

    if "kind" in meta:
        kind = meta["kind"]
        if not isinstance(kind, str) or kind not in VALID_KINDS:
            errors.append(
                f"{source}: 'kind' must be one of {list(VALID_KINDS)}, got {kind!r}"
            )

    if "stack" in meta:
        errors.extend(_validate_slug_list(meta["stack"], "stack", STACK_RE, source))

    if "tags" in meta:
        errors.extend(_validate_slug_list(meta["tags"], "tags", TAG_RE, source))

    for str_field in ("source_project", "approved_by"):
        if str_field in meta:
            val = meta[str_field]
            if not isinstance(val, str) or not val.strip():
                errors.append(
                    f"{source}: '{str_field}' must be a non-empty string"
                )

    if "created" in meta:
        if _normalize_date(meta["created"]) is None:
            errors.append(
                f"{source}: 'created' must be a valid ISO date YYYY-MM-DD, got {meta['created']!r}"
            )

    fm_title = meta.get("title")
    if "title" in meta:
        if not isinstance(fm_title, str) or not fm_title.strip():
            errors.append(f"{source}: 'title' must be a non-empty string when provided")

    h1_title = _extract_h1(body)
    effective_title = (
        fm_title.strip()
        if isinstance(fm_title, str) and fm_title.strip()
        else h1_title
    )
    if not effective_title:
        errors.append(
            f"{source}: resource must define a title in front matter or a '# Title' H1 heading"
        )

    content_body = _strip_leading_h1(body)
    if not content_body:
        errors.append(f"{source}: markdown body must contain content beyond the title")

    return errors


def parse_resource(
    path: Path, root: Path | None = None
) -> tuple[dict[str, Any] | None, list[str]]:
    """Read, parse, and validate a Markdown resource file."""
    rel = path.relative_to(root).as_posix() if root is not None else str(path)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return None, [f"{rel}: cannot read file ({exc})"]

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        return None, [f"{rel}: file must be valid UTF-8 ({exc})"]

    fm_text, body, split_errors = _split_front_matter(text)
    if split_errors:
        return None, [f"{rel}: {err}" for err in split_errors]

    try:
        meta = yaml.safe_load(fm_text)
    except yaml.YAMLError as exc:
        return None, [f"{rel}: invalid YAML front matter ({exc})"]

    errors = validate_resource(meta, body, source=rel)
    if errors:
        return None, errors

    title = (
        meta["title"].strip()
        if isinstance(meta.get("title"), str) and meta["title"].strip()
        else _extract_h1(body)
    )
    digest = hashlib.sha256(raw).hexdigest()
    resource: dict[str, Any] = {
        "id": meta["id"],
        "kind": meta["kind"],
        "title": title,
        "stack": list(meta["stack"]),
        "tags": list(meta["tags"]),
        "source_project": meta["source_project"].strip(),
        "approved_by": meta["approved_by"].strip(),
        "created": _normalize_date(meta["created"]),
        "path": rel,
        "hash": digest,
        "body": body.strip(),
    }
    return resource, []


def iter_resource_files(library_dir: Path) -> list[Path]:
    """Return sorted Markdown resource files under ``library_dir``.

    Excludes ``README.md`` and any file or directory whose name starts with
    ``_`` or ``.`` (such as ``_proposed/`` for unapproved B02 drafts).
    """
    files: list[Path] = []
    if not library_dir.is_dir():
        return files
    for path in library_dir.rglob("*.md"):
        rel = path.relative_to(library_dir)
        if any(part.startswith(("_", ".")) for part in rel.parts):
            continue
        if path.name.lower() == "readme.md":
            continue
        files.append(path)
    return sorted(files, key=lambda p: p.relative_to(library_dir).as_posix())


def build_index(resources: list[dict[str, Any]]) -> dict[str, Any]:
    """Build the deterministic ``index.yaml`` mapping from parsed resources."""
    ordered = sorted(resources, key=lambda r: r["id"])
    entries = [
        {
            "id": r["id"],
            "kind": r["kind"],
            "title": r["title"],
            "stack": list(r["stack"]),
            "tags": list(r["tags"]),
            "source_project": r["source_project"],
            "approved_by": r["approved_by"],
            "created": r["created"],
            "path": r["path"],
            "hash": r["hash"],
        }
        for r in ordered
    ]
    return {
        "schema_version": INDEX_SCHEMA_VERSION,
        "count": len(entries),
        "resources": entries,
    }


def render_index_yaml(index: dict[str, Any]) -> str:
    header = (
        "# Generated by library/validate.py --write-index. Do not edit by hand.\n"
    )
    dumped = yaml.safe_dump(
        index,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
    )
    return header + dumped


def to_contract_item(resource: dict[str, Any]) -> dict[str, Any]:
    """Convert a parsed resource to a contract v1.0 ``library_item`` object."""
    return {
        "id": resource["id"],
        "kind": resource["kind"],
        "title": resource["title"],
        "body": resource["body"],
        "stack": list(resource["stack"]),
    }


def validate_library(
    library_dir: Path, check_index: bool = True
) -> tuple[list[dict[str, Any]], list[str]]:
    """Validate all resources in ``library_dir`` and optionally ``index.yaml``."""
    errors: list[str] = []
    resources: list[dict[str, Any]] = []

    if not library_dir.is_dir():
        return [], [f"{library_dir}: library directory does not exist"]

    seen_ids: dict[str, str] = {}
    for md_path in iter_resource_files(library_dir):
        res, res_errors = parse_resource(md_path, root=library_dir)
        if res_errors:
            errors.extend(res_errors)
            continue
        assert res is not None
        rid = res["id"]
        if rid in seen_ids:
            errors.append(
                f"{res['path']}: duplicate resource id '{rid}' (already defined in {seen_ids[rid]})"
            )
            continue
        seen_ids[rid] = res["path"]
        resources.append(res)

    resources.sort(key=lambda r: r["id"])

    if check_index and not errors:
        index_path = library_dir / "index.yaml"
        if not index_path.is_file():
            errors.append("index.yaml: missing (run library/validate.py --write-index)")
        else:
            try:
                loaded = yaml.safe_load(index_path.read_text(encoding="utf-8"))
            except (OSError, yaml.YAMLError) as exc:
                errors.append(f"index.yaml: cannot parse ({exc})")
            else:
                expected = build_index(resources)
                if loaded != expected:
                    errors.append(
                        "index.yaml: out of sync with resources (run library/validate.py --write-index)"
                    )

    return resources, errors


def write_index(library_dir: Path) -> Path:
    """Validate all resources in ``library_dir`` and write ``index.yaml``."""
    resources, errors = validate_library(library_dir, check_index=False)
    if errors:
        raise ValueError("Cannot build index.yaml:\n" + "\n".join(errors))
    index = build_index(resources)
    index_path = library_dir / "index.yaml"
    tmp_path = library_dir / ".index.yaml.tmp"
    tmp_path.write_text(render_index_yaml(index), encoding="utf-8")
    tmp_path.replace(index_path)
    return index_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate Cauce collective library resources and index.yaml."
    )
    parser.add_argument(
        "--dir",
        type=Path,
        default=Path(__file__).resolve().parent,
        help="Path to the library directory (default: directory of this script).",
    )
    parser.add_argument(
        "--write-index",
        action="store_true",
        help="Regenerate index.yaml after validating all resources.",
    )
    parser.add_argument(
        "--no-index-check",
        action="store_true",
        help="Validate resources only, without checking index.yaml freshness.",
    )
    args = parser.parse_args(argv)

    if args.write_index:
        try:
            out = write_index(args.dir)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        resources, _ = validate_library(args.dir, check_index=True)
        print(f"OK: wrote {out} ({len(resources)} resources)")
        return 0

    resources, errors = validate_library(
        args.dir, check_index=not args.no_index_check
    )
    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    print(f"OK: {len(resources)} resources validated in {args.dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
