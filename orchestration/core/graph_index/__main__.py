"""Run from orchestration/ with python -m core.graph_index reindex [--changed]."""
import argparse
from pathlib import Path

from . import GraphIndex, Store, _git


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["reindex"])
    parser.add_argument("--changed", action="store_true")
    args = parser.parse_args()
    root = _git(Path.cwd(), "--show-toplevel") or Path.cwd()
    with Store.open(rebuild=False) as store:
        index = GraphIndex(store, root)
        paths = index.reindex(changed=args.changed)
        print(f"{len(paths)} files processed at {index.index_commit or 'uncommitted'}")


if __name__ == "__main__":
    main()
