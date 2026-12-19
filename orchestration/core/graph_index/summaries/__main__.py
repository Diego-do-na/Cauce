"""From orchestration/: python -m core.graph_index.summaries [repo-relative files...]"""
import argparse
from pathlib import Path

from .. import GraphIndex, Store, _git
from . import cached_modules, refresh


def main():
    parser = argparse.ArgumentParser(description="Summarize files after graph reindex")
    parser.add_argument("paths", nargs="*", help="Repository-relative files (default: all indexed)")
    args = parser.parse_args()
    root = _git(Path.cwd(), "--show-toplevel") or Path.cwd()
    with Store.open(rebuild=False) as store:
        paths = set(args.paths or store.graph_files())
        if not paths:
            parser.error("Empty index. Run python -m core.graph_index reindex first")
        try:
            written = refresh(GraphIndex(store, root), paths)
        except ValueError as error:
            parser.error(str(error))
        missing = len(paths) - len(cached_modules(store, paths))
        print(f"Generated {len(written)} summaries, missing {missing}")
        return int(bool(missing))


if __name__ == "__main__":
    raise SystemExit(main())
