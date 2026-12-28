"""`todo add|list|done|export`."""
import argparse
import sys

from . import export, store


def main(argv=None):
    parser = argparse.ArgumentParser(prog="todo")
    parser.add_argument("--file", default="tasks.json")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("add").add_argument("title")
    sub.add_parser("list").add_argument("--done", action="store_true", help="only done tasks")
    sub.add_parser("done").add_argument("id", type=int)
    sub.add_parser("export", help="CSV on standard output")
    args = parser.parse_args(argv)
    if args.command == "add":
        store.add(args.file, args.title)
    elif args.command == "done":
        store.mark_done(args.file, args.id)
    elif args.command == "export":
        export.to_csv(store.load(args.file), sys.stdout)
    else:
        for task in store.load(args.file):
            if args.done and not task["done"]:
                continue
            print(task["id"], "x" if task["done"] else " ", task["title"])
