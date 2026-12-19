"""Human review and approval workflow for ``library/_proposed/`` drafts.

Moving a proposal out of ``library/_proposed/`` is strictly a human action
(``auto=True`` is rejected). Approval validates the final resource against
B01's ``library/validate.py``, moves it to ``library/<kind>s/<Lnnn>-<slug>.md``,
regenerates ``library/index.yaml`` via ``write_index(library_dir)``, and
optionally syncs ``Store.upsert_library``.
"""

from __future__ import annotations

import datetime as _dt
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from ...store import Store
from .proposal import PROPOSAL_ONLY_FIELDS
from .validator import (
    KIND_DIRS,
    PROPOSED_DIRNAME,
    RESOURCE_ID_RE,
    existing_resource_ids,
    load_validator,
    next_resource_id,
    normalize_iso_date,
    render_markdown,
    slugify,
    split_front_matter,
)

_PLACEHOLDER_APPROVERS = frozenset({"", "pending", "todo", "tbd", "auto", "none", "unapproved"})
_BOILERPLATE_CALLOUT_RE = re.compile(
    r"^>\s*Borrador propuesto por `cauce retro`[^\n]*\n*",
    re.MULTILINE,
)


def _git_user_name(cwd: Path | None = None) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "config", "user.name"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    name = (proc.stdout or "").strip()
    return name or None


def _resolve_approver(explicit: str | None, draft_value: Any, cwd: Path) -> str:
    if explicit is not None:
        cleaned = explicit.strip()
        if not cleaned or cleaned.lower() in _PLACEHOLDER_APPROVERS:
            raise ValueError(f"invalid approved_by value: {explicit!r}")
        return cleaned
    if isinstance(draft_value, str):
        cleaned = draft_value.strip()
        if cleaned and cleaned.lower() not in _PLACEHOLDER_APPROVERS:
            return cleaned
    env_owner = os.environ.get("CAUCE_OWNER", "").strip()
    if env_owner and env_owner.lower() not in _PLACEHOLDER_APPROVERS:
        return env_owner
    git_name = _git_user_name(cwd)
    if git_name and git_name.lower() not in _PLACEHOLDER_APPROVERS:
        return git_name
    return "Diego"


def _extract_title(meta: dict[str, Any], body: str, validator: Any) -> str:
    fm_title = meta.get("title")
    if isinstance(fm_title, str) and fm_title.strip():
        return fm_title.strip()
    match = validator.H1_RE.search(body)
    return match.group(1).strip() if match else ""


def _strip_proposal_callout(body: str) -> str:
    cleaned = _BOILERPLATE_CALLOUT_RE.sub("", body)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip() + "\n"


def list_proposals(library_dir: Path | str) -> list[dict[str, Any]]:
    """List pending draft proposals under ``<library_dir>/_proposed/``."""
    lib_dir = Path(library_dir)
    proposed_dir = lib_dir / PROPOSED_DIRNAME
    if not proposed_dir.is_dir():
        return []
    validator = load_validator(lib_dir)
    items: list[dict[str, Any]] = []
    for path in sorted(proposed_dir.glob("*.md")):
        try:
            meta, body = split_front_matter(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            items.append(
                {
                    "id": path.stem.split("-", 1)[0],
                    "path": str(path),
                    "rel_path": f"{PROPOSED_DIRNAME}/{path.name}",
                    "error": str(exc),
                }
            )
            continue
        pid = str(meta.get("id") or meta.get("proposal_id") or path.stem.split("-", 1)[0])
        items.append(
            {
                "id": pid,
                "kind": meta.get("kind"),
                "title": _extract_title(meta, body, validator) or path.stem,
                "stack": list(meta.get("stack") or []),
                "tags": list(meta.get("tags") or []),
                "source_tasks": list(meta.get("source_tasks") or []),
                "created": normalize_iso_date(meta.get("created")),
                "path": str(path),
                "rel_path": f"{PROPOSED_DIRNAME}/{path.name}",
            }
        )
    return items


def find_proposal(library_dir: Path | str, proposal_id: str) -> Path:
    """Locate a pending proposal in ``<library_dir>/_proposed/`` by ID, stem, or filename."""
    needle = proposal_id.strip()
    if not needle:
        raise FileNotFoundError("proposal id must be non-empty")
    lib_dir = Path(library_dir)
    proposed_dir = lib_dir / PROPOSED_DIRNAME
    if not proposed_dir.is_dir():
        raise FileNotFoundError(f"no proposed directory at {proposed_dir}")

    candidates = sorted(proposed_dir.glob("*.md"))
    needle_low = needle.lower()

    # 1. Exact front-matter id / proposal_id match.
    for path in candidates:
        try:
            meta, _ = split_front_matter(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for field in ("id", "proposal_id"):
            val = str(meta.get(field) or "").strip()
            if val and val.lower() == needle_low:
                return path

    # 2. Exact filename, stem, or `<id>-...` prefix match.
    for path in candidates:
        if path.name.lower() == needle_low or path.stem.lower() == needle_low:
            return path
        prefix = path.stem.split("-", 1)[0].lower()
        if prefix == needle_low:
            return path

    raise FileNotFoundError(f"proposal {proposal_id!r} not found in {proposed_dir}")


def approve_proposal(
    library_dir: Path | str,
    proposal_id: str,
    *,
    approved_by: str | None = None,
    target_id: str | None = None,
    kind: str | None = None,
    store: Store | None = None,
    auto: bool = False,
) -> dict[str, Any]:
    """Validate and promote a pending proposal from ``library/_proposed/`` into
    ``library/<kind>s/<Lnnn>-<slug>.md`` and regenerate ``library/index.yaml``.

    Raises:
        PermissionError: when ``auto=True`` (auto mode can only propose).
        FileNotFoundError: when ``proposal_id`` does not exist in ``_proposed/``.
        ValueError: when front matter/body fails B01 validation or ``target_id``
            collides with an existing resource.
    """
    if auto:
        raise PermissionError(
            "auto mode can only propose resources in library/_proposed/; human approval is required"
        )

    lib_dir = Path(library_dir)
    validator = load_validator(lib_dir)
    src_path = find_proposal(lib_dir, proposal_id)
    original_bytes = src_path.read_bytes()
    meta, raw_body = split_front_matter(original_bytes.decode("utf-8"))

    existing_ids = existing_resource_ids(lib_dir)

    if target_id is not None:
        final_id = target_id.strip()
        if not validator.ID_RE.match(final_id):
            raise ValueError(
                f"target id {final_id!r} must match {validator.ID_RE.pattern!r} (e.g. L010)"
            )
        if final_id in existing_ids:
            raise ValueError(f"resource id {final_id!r} already exists in {lib_dir}")
    else:
        raw_id = str(meta.get("id") or "").strip()
        if RESOURCE_ID_RE.match(raw_id) and raw_id not in existing_ids:
            final_id = raw_id
        else:
            final_id = next_resource_id(lib_dir)

    final_kind = (kind or str(meta.get("kind") or "")).strip()
    approver = _resolve_approver(approved_by, meta.get("approved_by"), lib_dir)
    created_iso = normalize_iso_date(meta.get("created"), default_today=True) or _dt.date.today().isoformat()

    # Keep only B01 ALLOWED_FIELDS in deterministic order.
    final_meta: dict[str, Any] = {
        "id": final_id,
        "kind": final_kind,
    }
    if "title" in meta and meta["title"] is not None:
        final_meta["title"] = meta["title"]
    if "stack" in meta:
        final_meta["stack"] = meta["stack"]
    if "tags" in meta:
        final_meta["tags"] = meta["tags"]
    if "source_project" in meta:
        final_meta["source_project"] = meta["source_project"]
    final_meta["approved_by"] = approver
    final_meta["created"] = created_iso

    # Preserve any unexpected unknown keys (outside proposal-only keys) so
    # B01's validator rejects them explicitly instead of silently swallowing typos.
    for key, val in meta.items():
        if key in PROPOSAL_ONLY_FIELDS or key in final_meta:
            continue
        final_meta[key] = val

    final_body = _strip_proposal_callout(raw_body)
    errors = validator.validate_resource(final_meta, final_body, source=src_path.name)
    if errors:
        raise ValueError("Cannot approve invalid proposal:\n" + "\n".join(errors))

    dest_subdir = KIND_DIRS[final_kind]
    title = _extract_title(final_meta, final_body, validator)
    slug = slugify(title)
    dest_dir = lib_dir / dest_subdir
    dest_path = dest_dir / f"{final_id}-{slug}.md"
    if dest_path.exists():
        raise ValueError(f"destination already exists: {dest_path}")

    rendered = render_markdown(final_meta, final_body)

    # Atomic move + index regeneration with rollback on any error.
    dest_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_dir / f".{dest_path.name}.tmp"
    tmp_path.write_text(rendered, encoding="utf-8")
    tmp_path.replace(dest_path)
    src_path.unlink()
    try:
        index_path = validator.write_index(lib_dir)
        resources, val_errors = validator.validate_library(lib_dir, check_index=True)
        if val_errors:
            raise ValueError("\n".join(val_errors))
    except Exception:
        # Roll back so library/ and _proposed/ stay consistent.
        if dest_path.exists():
            dest_path.unlink()
        src_path.write_bytes(original_bytes)
        raise

    approved_res = next(r for r in resources if r["id"] == final_id)
    index_entry = validator.build_index([approved_res])["resources"][0]
    if store is not None:
        store.upsert_library(index_entry)

    return {
        "proposal_id": str(meta.get("id") or proposal_id),
        "id": final_id,
        "kind": approved_res["kind"],
        "title": approved_res["title"],
        "stack": approved_res["stack"],
        "tags": approved_res["tags"],
        "approved_by": approved_res["approved_by"],
        "created": approved_res["created"],
        "source_path": str(src_path),
        "dest_path": str(dest_path),
        "rel_path": approved_res["path"],
        "index_path": str(index_path),
        "hash": approved_res["hash"],
        "resource_count": len(resources),
    }


def reject_proposal(
    library_dir: Path | str,
    proposal_id: str,
    *,
    auto: bool = False,
) -> dict[str, Any]:
    """Delete a rejected proposal from ``library/_proposed/``."""
    if auto:
        raise PermissionError("auto mode cannot reject proposals; human review is required")
    lib_dir = Path(library_dir)
    src_path = find_proposal(lib_dir, proposal_id)
    src_path.unlink()
    return {
        "rejected": True,
        "proposal_id": proposal_id,
        "removed_path": str(src_path),
    }
