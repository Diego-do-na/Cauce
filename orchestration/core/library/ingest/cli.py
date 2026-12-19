"""CLI for ``python -m core.library.ingest``.

Subcommands:
    retro    Gather finished task handoffs and lessons and write draft
             proposals to ``library/_proposed/`` (never approves).
    approve  Move a reviewed proposal from ``library/_proposed/`` into
             ``library/<kind>s/`` and regenerate ``library/index.yaml``.
    list     List pending proposals in ``library/_proposed/``.
    reject   Remove a rejected proposal from ``library/_proposed/``.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from ...store import Store, default_db_path, default_tasks_file
from .approval import approve_proposal, list_proposals, reject_proposal
from .proposal import run_retro

_REPO_ROOT = Path(__file__).resolve().parents[4]


def _default_library_dir() -> Path:
    return _REPO_ROOT / "library"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m core.library.ingest",
        description="Propose and approve collective Cauce library resources.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    retro = sub.add_parser(
        "retro",
        help="Gather finished task handoffs/lessons and propose drafts in library/_proposed/.",
    )
    retro.add_argument(
        "--auto",
        action="store_true",
        help="Run in auto mode (strictly proposal-only; never approves or edits index.yaml).",
    )
    retro.add_argument(
        "--library-dir",
        type=Path,
        default=None,
        help="Path to the library directory (default: <repo>/library).",
    )
    retro.add_argument(
        "--db",
        type=Path,
        default=None,
        help="Path to the Cauce SQLite store DB.",
    )
    retro.add_argument(
        "--tasks-file",
        type=Path,
        default=None,
        help="Path to tasks.yaml to mirror into the store before running retro.",
    )
    retro.add_argument(
        "--task",
        action="append",
        dest="task_ids",
        default=None,
        help="Limit retro to specific completed task ID(s). May be repeated.",
    )
    retro.add_argument(
        "--since",
        default=None,
        help="Include only tasks/lessons on or after this ISO date/timestamp.",
    )
    retro.add_argument(
        "--project",
        default=None,
        help="source_project front matter value (default: repo folder name).",
    )
    retro.add_argument(
        "--max-proposals",
        type=int,
        default=10,
        help="Maximum number of proposals to generate (default: 10).",
    )
    retro.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview candidate proposals without writing files to library/_proposed/.",
    )
    retro.add_argument(
        "--no-memory",
        action="store_true",
        help="Read only completed task handoffs, skipping the store memory table.",
    )
    retro.add_argument(
        "--use-helper",
        action="store_true",
        help="Optionally polish drafts via Cauce's configured headless helper agent.",
    )
    retro.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON output.",
    )

    approve = sub.add_parser(
        "approve",
        help="Validate and move a proposal from library/_proposed/ into library/ and regenerate index.yaml.",
    )
    approve.add_argument(
        "proposal_id",
        help="Proposal ID (e.g. P001) or filename in library/_proposed/.",
    )
    approve.add_argument(
        "--approved-by",
        default=None,
        help="Human approver name (default: CAUCE_OWNER, git user.name, or Diego).",
    )
    approve.add_argument(
        "--id",
        dest="target_id",
        default=None,
        help="Explicit target Lnnn ID (default: next available Lnnn).",
    )
    approve.add_argument(
        "--kind",
        choices=("checklist", "pattern", "template", "postmortem"),
        default=None,
        help="Override resource kind upon approval.",
    )
    approve.add_argument(
        "--library-dir",
        type=Path,
        default=None,
        help="Path to the library directory (default: <repo>/library).",
    )
    approve.add_argument(
        "--db",
        type=Path,
        default=None,
        help="Optional SQLite store DB path to sync library_index.",
    )
    approve.add_argument(
        "--no-store",
        action="store_true",
        help="Do not update the local SQLite store.",
    )
    approve.add_argument(
        "--auto",
        action="store_true",
        help="Forbidden on approve: auto mode can only propose.",
    )
    approve.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON output.",
    )

    ls = sub.add_parser(
        "list",
        help="List pending proposals in library/_proposed/.",
    )
    ls.add_argument(
        "--library-dir",
        type=Path,
        default=None,
        help="Path to the library directory (default: <repo>/library).",
    )
    ls.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON output.",
    )

    reject = sub.add_parser(
        "reject",
        help="Remove a rejected proposal from library/_proposed/.",
    )
    reject.add_argument(
        "proposal_id",
        help="Proposal ID (e.g. P001) or filename in library/_proposed/.",
    )
    reject.add_argument(
        "--library-dir",
        type=Path,
        default=None,
        help="Path to the library directory (default: <repo>/library).",
    )
    reject.add_argument(
        "--auto",
        action="store_true",
        help="Forbidden on reject: human review is required.",
    )
    reject.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON output.",
    )

    return parser


def _open_retro_store(stack: ExitStack, db: Path | None, tasks_file: Path | None) -> Store:
    if db is not None:
        return stack.enter_context(
            Store.open(db, tasks_file=tasks_file, rebuild=tasks_file is not None)
        )
    if tasks_file is not None:
        tmp_dir = stack.enter_context(tempfile.TemporaryDirectory(prefix="cauce-retro-"))
        return stack.enter_context(
            Store.open(Path(tmp_dir) / "retro.db", tasks_file=tasks_file, rebuild=True)
        )
    try:
        default_tf = default_tasks_file()
    except Exception:  # noqa: BLE001
        default_tf = None
    rebuild = bool(default_tf and default_tf.is_file())
    return stack.enter_context(
        Store.open(default_db_path(), tasks_file=default_tf if rebuild else None, rebuild=rebuild)
    )


def _open_approve_store(
    stack: ExitStack,
    *,
    db: Path | None,
    no_store: bool,
    custom_library_dir: bool,
) -> Store | None:
    if no_store:
        return None
    if db is not None:
        return stack.enter_context(Store(db))
    if not custom_library_dir:
        default_db = default_db_path()
        if default_db.is_file():
            return stack.enter_context(Store(default_db))
    return None


def _print_retro_human(result: dict[str, Any]) -> None:
    proposed = result["proposed"]
    skipped = result["skipped"]
    header = (
        f"retro ({result['mode']}): scanned {result['tasks_scanned']} done task(s), "
        f"{result['evidence_count']} lesson/handoff item(s)"
    )
    print(header)
    if not proposed:
        print(f"No new proposals ({len(skipped)} skipped as already covered).")
        return
    action = "Would propose" if result["dry_run"] else "Proposed"
    for item in proposed:
        print(
            f"  {action} {item['id']} [{item['kind']}] {', '.join(item['stack'])} -> {item['rel_path']}"
        )
    if skipped:
        print(f"Skipped {len(skipped)} duplicate/already-covered candidate(s).")
    if not result["dry_run"]:
        print("Review drafts in library/_proposed/ and run: python -m core.library.ingest approve <id>")


def _print_approve_human(result: dict[str, Any]) -> None:
    print(
        f"Approved {result['proposal_id']} as {result['id']} ({result['kind']}) -> "
        f"{result['rel_path']} (approved_by={result['approved_by']}, "
        f"index.yaml updated: {result['resource_count']} resources)"
    )


def _print_list_human(items: list[dict[str, Any]]) -> None:
    if not items:
        print("No pending proposals in library/_proposed/.")
        return
    for item in items:
        if "error" in item:
            print(f"  {item['id']}  [INVALID: {item['error']}]  ({item['rel_path']})")
        else:
            stack = ",".join(item.get("stack") or [])
            print(f"  {item['id']}  [{item.get('kind')}]  ({stack})  {item.get('title')}  -> {item['rel_path']}")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    lib_dir = args.library_dir if args.library_dir is not None else _default_library_dir()

    try:
        with ExitStack() as stack:
            if args.command == "retro":
                store = _open_retro_store(stack, args.db, args.tasks_file)
                result = run_retro(
                    store,
                    lib_dir,
                    auto=args.auto,
                    task_ids=args.task_ids,
                    since=args.since,
                    source_project=args.project,
                    max_proposals=args.max_proposals,
                    dry_run=args.dry_run,
                    include_memory=not args.no_memory,
                    use_helper=args.use_helper,
                )
                if args.as_json:
                    print(json.dumps(result, ensure_ascii=False, indent=2))
                else:
                    _print_retro_human(result)
                return 0

            if args.command == "approve":
                store = _open_approve_store(
                    stack,
                    db=args.db,
                    no_store=args.no_store,
                    custom_library_dir=args.library_dir is not None,
                )
                result = approve_proposal(
                    lib_dir,
                    args.proposal_id,
                    approved_by=args.approved_by,
                    target_id=args.target_id,
                    kind=args.kind,
                    store=store,
                    auto=args.auto,
                )
                if args.as_json:
                    print(json.dumps(result, ensure_ascii=False, indent=2))
                else:
                    _print_approve_human(result)
                return 0

            if args.command == "list":
                items = list_proposals(lib_dir)
                if args.as_json:
                    print(json.dumps({"count": len(items), "proposals": items}, ensure_ascii=False, indent=2))
                else:
                    _print_list_human(items)
                return 0

            if args.command == "reject":
                result = reject_proposal(lib_dir, args.proposal_id, auto=args.auto)
                if args.as_json:
                    print(json.dumps(result, ensure_ascii=False, indent=2))
                else:
                    print(f"Rejected {result['proposal_id']} (removed {result['removed_path']})")
                return 0

    except (FileNotFoundError, ValueError, PermissionError) as exc:
        if getattr(args, "as_json", False):
            print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    return 0
