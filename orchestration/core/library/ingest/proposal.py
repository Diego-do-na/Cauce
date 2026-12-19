"""Synthesize candidate library drafts in ``library/_proposed/`` from retro inputs.

Deterministic and offline by default (no network or external CLI required),
with an optional ``synthesizer`` / helper-agent hook for polishing drafts.
Never writes outside ``library/_proposed/`` and never touches ``index.yaml``.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import re
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable, Iterable

from ..deliver import EXT_STACK
from ...store import Store
from .sources import EvidenceItem, RetroCorpus, TaskSnapshot, collect_retro_inputs
from .validator import (
    PROPOSED_DIRNAME,
    load_validator,
    next_proposal_id,
    normalize_iso_date,
    render_markdown,
    slugify,
    split_front_matter,
)

# Proposal-only front matter keys (stripped automatically on approval).
PROPOSAL_ONLY_FIELDS: frozenset[str] = frozenset(
    {"status", "proposal_id", "source_tasks", "source_memory", "fingerprint"}
)

_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9._+-]*")
_KNOWN_STACKS: frozenset[str] = frozenset(
    set(EXT_STACK.values())
    | {
        "python",
        "pytest",
        "sqlite",
        "fastapi",
        "pydantic",
        "docker",
        "git",
        "mcp",
        "cauce",
        "ast",
        "sse",
        "react",
        "nextjs",
        "postgres",
        "redis",
        "onnx",
        "bash",
        "yaml",
        "json",
    }
)
_KNOWN_TAGS: frozenset[str] = frozenset(
    {
        "api",
        "ast",
        "cache",
        "cli",
        "code-graph",
        "conflicts",
        "contract",
        "dates",
        "dedup",
        "events",
        "git",
        "graph",
        "handoff",
        "imports",
        "index",
        "ingest",
        "library",
        "lock",
        "mcp",
        "memory",
        "migrations",
        "packaging",
        "postmortem",
        "privacy",
        "pytest",
        "retro",
        "sandbox",
        "schema",
        "scope",
        "security",
        "sqlite",
        "sse",
        "stdio",
        "storage",
        "testing",
        "validation",
        "venv",
        "wal",
        "workflow",
        "worktree",
        "yaml",
    }
)

_KIND_KEYWORDS: dict[str, tuple[str, ...]] = {
    "postmortem": (
        "postmortem",
        "incident",
        "incidente",
        "bug",
        "crash",
        "broke",
        "rompio",
        "fallo",
        "failed",
        "failure",
        "shadow",
        "collision",
        "race",
        "deadlock",
        "trap",
        "trampa",
        "gotcha",
        "corrupt",
        "nunca",
        "never",
        "silenciosamente",
        "silently",
    ),
    "checklist": (
        "checklist",
        "verify",
        "verifica",
        "preflight",
        "antes de",
        "before",
        "workflow",
        "flujo",
        "review",
        "merge",
        "release",
        "pasos",
        "siempre",
        "always",
    ),
    "template": (
        "template",
        "plantilla",
        "front matter",
        "formato",
        "format",
        "schema",
        "estructura",
        "boilerplate",
        "handoff",
    ),
    "pattern": (
        "pattern",
        "patron",
        "patrón",
        "migration",
        "migracion",
        "migración",
        "wal",
        "atomic",
        "cache",
        "lock",
        "retry",
        "index",
        "sandbox",
        "cursor",
        "normalize",
        "normaliza",
    ),
}

_KIND_LABEL_ES: dict[str, str] = {
    "postmortem": "Trampas y postmortem",
    "checklist": "Checklist operativo",
    "template": "Plantilla y formato",
    "pattern": "Patrón reutilizable",
}

Synthesizer = Callable[[dict[str, Any]], dict[str, Any] | None]


def _normalize_text(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split()).rstrip(".! ")


def _tokens(text: str) -> set[str]:
    return set(_TOKEN_RE.findall(text.lower()))


def _infer_stack_for_item(item: EvidenceItem, validator: Any) -> list[str]:
    found: set[str] = set()
    for raw_path in item.paths:
        p = str(raw_path).replace("\\", "/")
        suffix = Path(p).suffix.lower()
        if suffix in EXT_STACK:
            found.add(EXT_STACK[suffix])
        for seg in p.split("/"):
            for tok in _tokens(seg):
                if tok in _KNOWN_STACKS:
                    found.add(tok)
    for tok in _tokens(f"{item.text} {item.task_title}"):
        if tok in _KNOWN_STACKS:
            found.add(tok)
    for k in item.kinds:
        low = k.lower().strip()
        if low in _KNOWN_STACKS:
            found.add(low)
    valid = sorted(s for s in found if validator.STACK_RE.match(s))
    return valid or ["cauce"]


def _infer_kind(items: list[EvidenceItem]) -> str:
    blob = " ".join(f"{it.text} {it.task_title}" for it in items).lower()
    scores: dict[str, int] = {}
    for kind, words in _KIND_KEYWORDS.items():
        scores[kind] = sum(1 for w in words if w in blob)
    # Deterministic tie-breaking: pattern > postmortem > checklist > template
    priority = ("pattern", "postmortem", "checklist", "template")
    best = max(priority, key=lambda k: (scores[k], -priority.index(k)))
    return best if scores[best] > 0 else "pattern"


def _infer_tags(items: list[EvidenceItem], stack: list[str], kind: str, validator: Any) -> list[str]:
    found: set[str] = set()
    for it in items:
        for tok in _tokens(f"{it.text} {it.task_title}"):
            if tok in _KNOWN_TAGS:
                found.add(tok)
        for p in it.paths:
            for seg in str(p).replace("\\", "/").split("/"):
                stem = Path(seg).stem.lower().replace("_", "-")
                if stem in _KNOWN_TAGS:
                    found.add(stem)
        for k in it.kinds:
            slug = k.lower().strip().replace("_", "-")
            if validator.TAG_RE.match(slug):
                found.add(slug)
    if kind == "postmortem":
        found.add("postmortem")
    valid = sorted(t for t in found if validator.TAG_RE.match(t))
    if not valid:
        valid = [t for t in stack[:2] if validator.TAG_RE.match(t)] or [kind]
    return valid[:6]


def _fingerprint(kind: str, primary_stack: str, items: list[EvidenceItem]) -> str:
    payload = "|".join([kind, primary_stack, *sorted(_normalize_text(it.text) for it in items)])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _existing_fingerprints_and_bodies(
    library_dir: Path, validator: Any
) -> tuple[set[str], list[str]]:
    """Collect fingerprints from ``_proposed/`` and normalized bodies from
    both approved resources and pending proposals for deduplication."""
    fingerprints: set[str] = set()
    bodies: list[str] = []

    if library_dir.is_dir():
        for md in validator.iter_resource_files(library_dir):
            res, errors = validator.parse_resource(md, root=library_dir)
            if res is not None and not errors:
                bodies.append(_normalize_text(res["body"]))

    proposed_dir = library_dir / PROPOSED_DIRNAME
    if proposed_dir.is_dir():
        for md in sorted(proposed_dir.glob("*.md")):
            try:
                meta, body = split_front_matter(md.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            fp = str(meta.get("fingerprint") or "").strip()
            if fp:
                fingerprints.add(fp)
            bodies.append(_normalize_text(body))

    return fingerprints, bodies


def _already_covered(items: list[EvidenceItem], existing_bodies: list[str]) -> bool:
    """True when at least 80% of this candidate's lesson texts already appear
    verbatim (normalized) in existing approved or proposed resources."""
    if not items or not existing_bodies:
        return False
    norm_lessons = [_normalize_text(it.text) for it in items if _normalize_text(it.text)]
    if not norm_lessons:
        return False
    covered = sum(
        1 for ln in norm_lessons if any(ln in body for body in existing_bodies)
    )
    return (covered / len(norm_lessons)) >= 0.8


def _build_title(kind: str, stack: list[str], items: list[EvidenceItem]) -> str:
    label = _KIND_LABEL_ES.get(kind, "Recurso")
    stack_label = " / ".join(stack[:2])
    titles = [it.task_title.strip() for it in items if it.task_title.strip()]
    if len(set(titles)) == 1 and titles:
        topic = titles[0]
        if len(topic) <= 68:
            return f"{label}: {topic}"
    return f"{label} ({stack_label})"


def _build_body(
    proposal_id: str,
    title: str,
    items: list[EvidenceItem],
    task_snaps: dict[str, TaskSnapshot],
) -> str:
    task_ids = sorted({it.task_id for it in items if it.task_id})
    origin_note = (
        f"desde tareas cerradas ({', '.join(task_ids)})"
        if task_ids
        else "desde memoria del proyecto"
    )
    lines: list[str] = [
        f"# {title}",
        "",
        (
            f"> Borrador propuesto por `cauce retro` {origin_note}. "
            f"Revisa y aprueba con `python -m core.library.ingest approve {proposal_id}`."
        ),
        "",
        "## Lecciones clave",
    ]
    for it in items[:10]:
        suffix = f" ({it.task_id})" if it.task_id else ""
        lines.append(f"- {it.text.strip()}{suffix}")

    relevant_snaps = [task_snaps[tid] for tid in task_ids if tid in task_snaps]
    if relevant_snaps:
        lines.extend(["", "## Contexto de tareas"])
        for snap in relevant_snaps[:6]:
            files_preview = ", ".join(snap.files[:4] or snap.scope[:3])
            extra = f" — `{files_preview}`" if files_preview else ""
            lines.append(f"- **{snap.task_id}**: {snap.title}{extra}")
    return "\n".join(lines).strip() + "\n"


def _maybe_polish_with_helper(draft: dict[str, Any]) -> dict[str, Any] | None:
    """Optional headless helper call; returns None when helper is unavailable."""
    try:
        from headless import run_headless  # noqa: PLC0415
    except ImportError:
        return None
    prompt = (
        "Improve the title and Markdown body of this Cauce library proposal. "
        "Keep it concise (<1200 chars), actionable, and strictly faithful to the "
        "lessons below. Return ONLY Markdown starting with '# Title'.\n\n"
        f"KIND: {draft['kind']}\nSTACK: {', '.join(draft['stack'])}\n"
        f"TAGS: {', '.join(draft['tags'])}\n\n"
        f"CURRENT DRAFT:\n{draft['body']}"
    )
    out = run_headless(prompt)
    if not out or not out.lstrip().startswith("# "):
        return None
    first_line = out.lstrip().splitlines()[0].lstrip("#").strip()
    if not first_line:
        return None
    return {"title": first_line, "body": out.strip() + "\n"}


def _default_project_name(library_dir: Path) -> str:
    parent = library_dir.resolve().parent
    return parent.name or "Cauce"


def run_retro(
    store: Store,
    library_dir: Path | str,
    *,
    auto: bool = False,
    task_ids: Iterable[str] | None = None,
    since: str | None = None,
    source_project: str | None = None,
    max_proposals: int = 10,
    dry_run: bool = False,
    include_memory: bool = True,
    extra_handoffs: Iterable[tuple[str, str]] | None = None,
    use_helper: bool = False,
    synthesizer: Synthesizer | None = None,
    created: str | None = None,
) -> dict[str, Any]:
    """Gather handoffs & lessons from finished tasks and propose library drafts
    under ``<library_dir>/_proposed/``.

    Invariant: ``run_retro`` (and especially ``auto=True``) ONLY writes drafts
    inside ``library/_proposed/``. It NEVER approves resources, NEVER writes to
    approved folders, and NEVER modifies ``library/index.yaml``.
    """
    lib_dir = Path(library_dir)
    proposed_dir = lib_dir / PROPOSED_DIRNAME
    validator = load_validator(lib_dir)

    corpus: RetroCorpus = collect_retro_inputs(
        store,
        task_ids=task_ids,
        since=since,
        include_memory=include_memory,
        extra_handoffs=extra_handoffs,
    )
    task_snaps = {snap.task_id: snap for snap in corpus.tasks}

    if not corpus.items or max_proposals <= 0:
        return {
            "mode": "auto" if auto else "manual",
            "auto_approved": False,
            "dry_run": dry_run,
            "library_dir": str(lib_dir),
            "proposed_dir": str(proposed_dir),
            "tasks_scanned": len(corpus.tasks),
            "evidence_count": len(corpus.items),
            "proposed": [],
            "skipped": [],
        }

    # Group evidence items by (primary_stack, kind) for cohesive, low-noise drafts.
    groups: dict[tuple[str, str], list[EvidenceItem]] = defaultdict(list)
    item_stacks: dict[int, list[str]] = {}
    for idx, item in enumerate(corpus.items):
        st = _infer_stack_for_item(item, validator)
        item_stacks[idx] = st
        kind = _infer_kind([item])
        primary = st[0]
        groups[(primary, kind)].append(item)

    # Rank groups deterministically: higher signal (uses + item count + task breadth) first.
    ranked_groups: list[tuple[tuple[int, int, str, str], str, str, list[EvidenceItem]]] = []
    for (primary, kind), grp_items in groups.items():
        total_uses = sum(it.uses for it in grp_items)
        distinct_tasks = len({it.task_id for it in grp_items if it.task_id})
        signal = total_uses * 2 + len(grp_items) * 3 + distinct_tasks * 2
        ranked_groups.append(((-signal, -len(grp_items), primary, kind), primary, kind, grp_items))
    ranked_groups.sort(key=lambda row: row[0])

    existing_fps, existing_bodies = _existing_fingerprints_and_bodies(lib_dir, validator)
    project_name = (source_project or _default_project_name(lib_dir)).strip() or "Cauce"
    created_iso = normalize_iso_date(created, default_today=True) or _dt.date.today().isoformat()

    proposed: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    allocated_ids: set[str] = set()

    def _alloc_pid() -> str:
        base = next_proposal_id(proposed_dir)
        num = int(base[1:])
        while f"P{num:03d}" in allocated_ids:
            num += 1
        pid = f"P{num:03d}"
        allocated_ids.add(pid)
        return pid

    for _, primary, kind, grp_items in ranked_groups:
        if len(proposed) >= max_proposals:
            break
        fp = _fingerprint(kind, primary, grp_items)
        if fp in existing_fps or _already_covered(grp_items, existing_bodies):
            skipped.append(
                {
                    "reason": "duplicate",
                    "fingerprint": fp,
                    "kind": kind,
                    "primary_stack": primary,
                    "items": len(grp_items),
                }
            )
            continue

        # Combine stack slugs across all items in the group (primary first).
        merged_stacks: list[str] = [primary]
        for it in grp_items:
            for s in _infer_stack_for_item(it, validator):
                if s not in merged_stacks:
                    merged_stacks.append(s)
        merged_stacks = merged_stacks[:5]
        tags = _infer_tags(grp_items, merged_stacks, kind, validator)
        source_tasks = sorted({it.task_id for it in grp_items if it.task_id})
        source_memory = sorted({it.memory_id for it in grp_items if it.memory_id})

        pid = _alloc_pid()
        title = _build_title(kind, merged_stacks, grp_items)
        body = _build_body(pid, title, grp_items, task_snaps)

        draft_ctx = {
            "id": pid,
            "kind": kind,
            "title": title,
            "stack": merged_stacks,
            "tags": tags,
            "body": body,
            "source_tasks": source_tasks,
            "source_memory": source_memory,
            "lessons": [it.text for it in grp_items],
        }
        active_synth = synthesizer or (_maybe_polish_with_helper if use_helper else None)
        if active_synth is not None:
            polished = active_synth(dict(draft_ctx))
            if isinstance(polished, dict):
                if isinstance(polished.get("title"), str) and polished["title"].strip():
                    title = polished["title"].strip()
                if isinstance(polished.get("body"), str) and polished["body"].strip():
                    body = polished["body"].strip() + "\n"
                    if not validator.H1_RE.search(body):
                        body = f"# {title}\n\n{body}"
                if polished.get("kind") in validator.VALID_KINDS:
                    kind = polished["kind"]

        fm: dict[str, Any] = {
            "id": pid,
            "status": "proposed",
            "kind": kind,
            "stack": merged_stacks,
            "tags": tags,
            "source_project": project_name,
            "approved_by": "",
            "created": created_iso,
            "source_tasks": source_tasks,
            "source_memory": source_memory,
            "fingerprint": fp,
        }

        filename = f"{pid}-{slugify(title)}.md"
        dest = proposed_dir / filename
        rendered = render_markdown(fm, body)

        if not dry_run:
            proposed_dir.mkdir(parents=True, exist_ok=True)
            tmp_path = proposed_dir / f".{filename}.tmp"
            tmp_path.write_text(rendered, encoding="utf-8")
            tmp_path.replace(dest)

        existing_fps.add(fp)
        existing_bodies.append(_normalize_text(body))

        proposed.append(
            {
                "id": pid,
                "kind": kind,
                "title": title,
                "stack": merged_stacks,
                "tags": tags,
                "source_tasks": source_tasks,
                "source_memory": source_memory,
                "fingerprint": fp,
                "path": str(dest),
                "rel_path": f"{PROPOSED_DIRNAME}/{filename}",
                "written": not dry_run,
            }
        )

    return {
        "mode": "auto" if auto else "manual",
        "auto_approved": False,
        "dry_run": dry_run,
        "library_dir": str(lib_dir),
        "proposed_dir": str(proposed_dir),
        "tasks_scanned": len(corpus.tasks),
        "evidence_count": len(corpus.items),
        "proposed": proposed,
        "skipped": skipped,
    }
