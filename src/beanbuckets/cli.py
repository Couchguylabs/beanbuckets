"""beanbuckets command line: rename or merge a bucket."""
import argparse
import sys
from pathlib import Path

from .rename import RenameError, apply_edits, plan, restore


def _load(ledger):
    from beancount import loader
    return loader.load_file(ledger)


def rename(ledger, account, old, new, dry_run=False, load=_load,
           out=sys.stdout, err=sys.stderr) -> int:
    path = Path(ledger).expanduser().resolve()
    if not path.is_file():
        print(f"ledger not found: {path}", file=err)
        return 2
    try:
        result = plan(str(path), account, old, new)
    except (OSError, RenameError) as exc:
        print(f"nothing changed: {exc}", file=err)
        return 1

    verb = "merge" if result.merge else "rename"
    for edit in result.edits:
        where = f"{Path(edit.filename).name}:{edit.lineno}"
        before = edit.old.rstrip("\r\n").strip()
        after = "(removed)" if edit.new is None else edit.new.rstrip("\r\n").strip()
        print(f"  {where}: {before}  ->  {after}", file=out)
    if dry_run:
        print(f"would {verb} {account} {old} -> {new}: {len(result.edits)} line(s)", file=out)
        return 0

    _entries, errors, _opts = load(str(path))
    try:
        originals = apply_edits(result.edits)
    except (OSError, RenameError) as exc:
        print(f"nothing changed: {exc}", file=err)
        return 1
    _entries, new_errors, _opts = load(str(path))
    if len(new_errors) > len(errors):
        restore(originals)
        print("nothing changed: the edits caused ledger errors:", file=err)
        for e in new_errors[len(errors):][:10]:
            print(f"  {getattr(e, 'message', e)}", file=err)
        return 1
    print(f"{verb}d {account} {old} -> {new}: {len(result.edits)} line(s)", file=out)
    return 0


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="beanbuckets", description="Buckets for Beancount.")
    sub = parser.add_subparsers(dest="command", required=True)
    ren = sub.add_parser("rename", help="rename a bucket, or merge it into another")
    ren.add_argument("ledger", help="the ledger's main file")
    ren.add_argument("account", help="the bucketed account, e.g. Assets:Bank:Savings")
    ren.add_argument("old", help="the bucket to rename")
    ren.add_argument("new", help="its new name; an existing bucket (or Unallocated) merges")
    ren.add_argument("-n", "--dry-run", action="store_true", help="show changes, write nothing")
    args = parser.parse_args(argv)
    sys.exit(rename(args.ledger, args.account, args.old, args.new, dry_run=args.dry_run))


if __name__ == "__main__":
    main()
