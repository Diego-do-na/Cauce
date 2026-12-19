"""Bridge to B01's ``library/validate.py`` plus front-matter/ID helpers.

Loads ``validate.py`` via ``importlib`` (it is intentionally standalone and not
a Python package), trying ``<library_dir>/validate.py`` first and falling back
to the repository's ``library/validate.py``.
"""

from __future__ import annotations

import datetime as _dt
import importlib.util
import re
import unicodedata
from pathlib import Path
from types import ModuleType
from typing import Any

import yaml

PROPOSED_DIRNAME = "_proposed"
KIND_DIRS: dict[str, str] = {
    "checklist": "checklists",
    "pattern": "patterns",
    "template": "templates",
    "postmortem": "postmortems",
}

PROPOSAL_ID_RE = re.compile(r"^P([0-9]{3,})$")
RESOURCE_ID_RE = re.compile(r"^L([0-9]{3,})$")
_SLUG_INVALID_RE = re.compile(r"[^a-z0-9]+")

_REPO_ROOT = Path(__file__).resolve().parents[4]


def load_validator(library_dir: Path | str | None = None) -> ModuleType:
    """Load B01's ``library/validate.py`` module."""
    candidates: list[Path] = []
    if library_dir is not None:
        candidates.append(Path(library_dir) / "validate.py")
    candidates.append(_REPO_ROOT / "library" / "validate.py")

    target = next((p for p in candidates if p.is_file()), None)
    if target is None:
        searched = ", ".join(str(p) for p in candidates)
        raise FileNotFoundError(f"library/validate.py not found (checked: {searched})")

    spec = importlib.util.spec_from_file_location("cauce_library_validate_ingest", target)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load validator from {target}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def normalize_iso_date(value: Any, *, default_today: bool = False) -> str | None:
    """Normalize a YAML date/string to ``YYYY-MM-DD`` (PyYAML parses unquoted
    ISO dates as ``datetime.date``)."""
    if value is None:
        return _dt.date.today().isoformat() if default_today else None
    if isinstance(value, _dt.datetime):
        return value.date().isoformat()
    if isinstance(value, _dt.date):
        return value.isoformat()
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return _dt.date.today().isoformat() if default_today else None
        # Accept full ISO timestamps by taking their YYYY-MM-DD prefix.
        prefix = text[:10]
        try:
            _dt.date.fromisoformat(prefix)
            return prefix
        except ValueError:
            return None
    return None


def slugify(text: str, max_len: int = 48) -> str:
    """ASCII lowercase hyphen-separated filename slug."""
    norm = unicodedata.normalize("NFKD", text or "")
    ascii_text = norm.encode("ascii", "ignore").decode("ascii").lower()
    slug = _SLUG_INVALID_RE.sub("-", ascii_text).strip("-")
    if len(slug) > max_len:
        slug = slug[:max_len].rstrip("-")
    return slug or "resource"


def split_front_matter(text: str) -> tuple[dict[str, Any], str]:
    """Parse leading YAML front matter (``---`` ... ``---``) and Markdown body."""
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        raise ValueError("missing YAML front matter opening '---' on line 1")
    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        raise ValueError("missing closing '---' for YAML front matter")
    fm_text = "".join(lines[1:end_idx])
    body = "".join(lines[end_idx + 1 :]).lstrip("\r\n")
    meta = yaml.safe_load(fm_text)
    if not isinstance(meta, dict):
        raise ValueError("front matter must be a YAML mapping")
    if "created" in meta:
        iso = normalize_iso_date(meta["created"])
        if iso is not None:
            meta["created"] = iso
    return meta, body


def _quote_yaml_date(dumped: str) -> str:
    """Ensure ``created`` uses double-quoted ISO ``"YYYY-MM-DD"`` matching B01 style."""
    return re.sub(
        r"""^(created:\s*)['"]?(\d{4}-\d{2}-\d{2})['"]?\s*$""",
        r'\1"\2"',
        dumped,
        flags=re.MULTILINE,
    )


def render_markdown(meta: dict[str, Any], body: str) -> str:
    """Serialize front matter + Markdown body deterministically."""
    clean_meta = dict(meta)
    if "created" in clean_meta:
        iso = normalize_iso_date(clean_meta["created"])
        if iso is not None:
            clean_meta["created"] = iso
    dumped = yaml.safe_dump(
        clean_meta,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
    )
    dumped = _quote_yaml_date(dumped).rstrip("\n")
    body_clean = body.strip()
    return f"---\n{dumped}\n---\n{body_clean}\n"


def existing_resource_ids(library_dir: Path) -> set[str]:
    """All valid approved resource IDs currently in ``library_dir``."""
    validator = load_validator(library_dir)
    ids: set[str] = set()
    for md_path in validator.iter_resource_files(library_dir):
        res, errors = validator.parse_resource(md_path, root=library_dir)
        if res is not None and not errors:
            ids.add(res["id"])
    return ids


def next_resource_id(library_dir: Path) -> str:
    """Allocate the next unused ``Lnnn`` resource ID for ``library_dir``."""
    highest = 0
    for rid in existing_resource_ids(library_dir):
        m = RESOURCE_ID_RE.match(rid)
        if m:
            highest = max(highest, int(m.group(1)))
    return f"L{highest + 1:03d}"


def next_proposal_id(proposed_dir: Path) -> str:
    """Allocate the next unused ``Pnnn`` proposal ID inside ``_proposed/``."""
    highest = 0
    if proposed_dir.is_dir():
        for path in sorted(proposed_dir.glob("*.md")):
            m = PROPOSAL_ID_RE.match(path.stem.split("-", 1)[0])
            if m:
                highest = max(highest, int(m.group(1)))
            try:
                meta, _ = split_front_matter(path.read_text(encoding="utf-8"))
            except (OSError, ValueError, yaml.YAMLError):
                continue
            for field in ("id", "proposal_id"):
                val = str(meta.get(field) or "")
                fm_match = PROPOSAL_ID_RE.match(val)
                if fm_match:
                    highest = max(highest, int(fm_match.group(1)))
    return f"P{highest + 1:03d}"
