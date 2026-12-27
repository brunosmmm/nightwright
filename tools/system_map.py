#!/usr/bin/env python3
"""Check the system map in docs/specs/map/ (SPEC-0788): a thin wrapper over
`src/nightwright/system_map.py`, the module behind `nw spec map`. Exit 1 on errors."""
import argparse
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location("_nw_system_map",
                                                  ROOT / "src" / "nightwright" / "system_map.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Check the system map (SPEC-0788).")
    ap.add_argument("--root", default=ROOT, type=Path,
                    help="project to check (default: this checkout)")
    ap.add_argument("--base", metavar="REF",
                    help="judge against the merge base of HEAD and REF (default: $NW_BASE, else "
                         "origin/HEAD, origin/main and main)")
    ap.add_argument("--unplaced", action="store_true", help="print the whole unplaced list")
    args = ap.parse_args(argv)
    if not args.root.is_dir():
        ap.error(f"--root {args.root}: not a directory")
    return _load().run(args.root, args.base, args.unplaced)


if __name__ == "__main__":
    sys.exit(main())
