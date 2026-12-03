"""Rename or merge a bucket by rewriting the ledger's text.

Works on the files directly (no beancount needed): the `buckets:` line on the
account's `open`, `bucket:` / `bucket-split:` on that account's postings, and
`from:` / `to:` on its `bucket-move` directives.
"""
import glob
import os
import re
from dataclasses import dataclass, field
from decimal import Decimal

from .plugin import NAME, UNALLOCATED

HEADER = re.compile(r"^\d{4}-\d\d-\d\d\s+(\S+)(.*)$")
META = re.compile(r'^(\s+)([a-z][\w-]*):(\s*)"((?:[^"\\]|\\.)*)"(.*)$', re.S)
POSTING = re.compile(r"^(\s+)(?:[!*]\s+)?([A-Z][A-Za-z0-9-]*(?::[A-Za-z0-9-]+)+)")
OPEN_ACCOUNT = re.compile(r"^\S+\s+open\s+(\S+)")
MOVE = re.compile(r'^\S+\s+custom\s+"bucket-move"\s+(\S+)')
INCLUDE = re.compile(r'^include\s+"((?:[^"\\]|\\.)*)"')


class RenameError(Exception):
    pass


@dataclass
class Edit:
    filename: str
    lineno: int          # 1-based
    old: str
    new: str | None      # None = delete the line


@dataclass
class Plan:
    merge: bool
    edits: list[Edit] = field(default_factory=list)


def ledger_files(ledger):
    """Every file in the ledger, following includes."""
    order = []

    def visit(path):
        path = os.path.realpath(path)
        if path in order:
            return
        order.append(path)
        try:
            lines = open(path, encoding="utf-8").read().splitlines()
        except OSError:
            return
        for line in lines:
            found = INCLUDE.match(line)
            if found:
                for match in sorted(glob.glob(os.path.join(os.path.dirname(path),
                                                           found.group(1)))):
                    visit(match)

    visit(ledger)
    return order


def blocks(lines):
    """(start, end) index pairs of each dated entry: its header and indented lines."""
    start = None
    for i, line in enumerate(lines):
        if HEADER.match(line):
            if start is not None:
                yield start, i
            start = i
        elif start is not None and not (line.startswith((" ", "\t")) and line.strip()):
            yield start, i
            start = None
    if start is not None:
        yield start, len(lines)


def _names(text):
    return [n.strip() for n in text.split(",")]


def _rename_split(text, old, new):
    pieces, out = [], {}
    for part in text.split(","):
        bits = part.split()
        if len(bits) != 2:
            return None             # leave a malformed split for the plugin to report
        name, number = bits
        name = new if name == old else name
        if name in out:
            out[name] += Decimal(number)
        else:
            out[name] = Decimal(number)
            pieces.append(name)
    return ", ".join(f"{n} {out[n]}" for n in pieces)


def _with_value(match, value):
    indent, key, gap, _old, rest = match.groups()
    return f'{indent}{key}:{gap}"{value}"{rest}'


def plan(ledger, account, old, new):
    files = {f: open(f, encoding="utf-8").read().splitlines(keepends=True)
             for f in ledger_files(ledger)}

    # Which accounts have buckets, and this account's list.
    bucketed, names, names_at = set(), None, None
    for f, lines in files.items():
        for s, e in blocks(lines):
            found = OPEN_ACCOUNT.match(lines[s])
            if not found:
                continue
            for i in range(s + 1, e):
                meta = META.match(lines[i])
                if meta and meta.group(2) == "buckets":
                    bucketed.add(found.group(1))
                    if found.group(1) == account:
                        names, names_at = _names(meta.group(4)), (f, i, meta)
    if names is None:
        raise RenameError(f"{account} has no `buckets:` line")
    if old == UNALLOCATED:
        raise RenameError(f"{UNALLOCATED} can't be renamed")
    if old not in names:
        raise RenameError(f"{old!r} isn't one of {account}'s buckets: {', '.join(names)}")
    if new == old:
        raise RenameError("the old and new names are the same")
    merge = new in names or new == UNALLOCATED
    if not merge and not NAME.match(new):
        raise RenameError(f"{new!r} isn't a valid bucket name")

    result = Plan(merge=merge)
    f, i, meta = names_at
    kept = [n for n in names if n != old] if merge else [new if n == old else n for n in names]
    result.edits.append(Edit(f, i + 1, files[f][i], _with_value(meta, ", ".join(kept))))

    for f, lines in files.items():
        for s, e in blocks(lines):
            head = HEADER.match(lines[s])
            if MOVE.match(lines[s]):
                if MOVE.match(lines[s]).group(1) == account:
                    _plan_move(result, f, lines, s, e, old, new)
                continue
            if head.group(1) not in ("*", "!", "txn") and not re.fullmatch(r"[A-Z]", head.group(1)):
                continue
            _plan_txn(result, f, lines, s, e, account, bucketed, old, new)
    return result


def _plan_move(result, f, lines, s, e, old, new):
    values, metas = {"from": UNALLOCATED}, {}
    for i in range(s + 1, e):
        meta = META.match(lines[i])
        if meta and meta.group(2) in ("from", "to"):
            values[meta.group(2)] = meta.group(4)
            metas[meta.group(2)] = (i, meta)
    renamed = {k: (new if v == old else v) for k, v in values.items()}
    if renamed.get("from") == renamed.get("to"):        # merged into one bucket: drop it
        for i in range(s, e):
            result.edits.append(Edit(f, i + 1, lines[i], None))
        return
    for key, (i, meta) in metas.items():
        if meta.group(4) == old:
            result.edits.append(Edit(f, i + 1, lines[i], _with_value(meta, new)))


def _plan_txn(result, f, lines, s, e, account, bucketed, old, new):
    postings = []              # (index, indent, account)
    for i in range(s + 1, e):
        found = POSTING.match(lines[i])
        if found and not META.match(lines[i]):
            postings.append((i, len(found.group(1)), found.group(2)))
    ours = [p for p in postings if p[2] in bucketed]
    txn_level_is_ours = len(ours) == 1 and ours[0][2] == account

    current = None             # the posting the following deeper lines belong to
    for i in range(s + 1, e):
        posting = next((p for p in postings if p[0] == i), None)
        if posting:
            current = posting
            continue
        meta = META.match(lines[i])
        if not meta or meta.group(2) not in ("bucket", "bucket-split"):
            continue
        if current is None:
            if not txn_level_is_ours:
                continue
        elif not (len(meta.group(1)) > current[1] and current[2] == account):
            continue
        if meta.group(2) == "bucket" and meta.group(4) == old:
            result.edits.append(Edit(f, i + 1, lines[i], _with_value(meta, new)))
        elif meta.group(2) == "bucket-split":
            text = _rename_split(meta.group(4), old, new)
            if text is not None and text != meta.group(4):
                result.edits.append(Edit(f, i + 1, lines[i], _with_value(meta, text)))


def apply_edits(edits):
    """Write the edits. Returns each file's original text, for undo."""
    by_file = {}
    for edit in edits:
        by_file.setdefault(edit.filename, []).append(edit)
    originals = {}
    for f, file_edits in by_file.items():
        with open(f, encoding="utf-8", newline="") as fh:
            original = fh.read()
        lines = original.splitlines(keepends=True)
        for edit in sorted(file_edits, key=lambda x: x.lineno, reverse=True):
            if lines[edit.lineno - 1] != edit.old:
                raise RenameError(f"{f}:{edit.lineno} changed while planning; nothing written")
            if edit.new is None:
                del lines[edit.lineno - 1]
            else:
                lines[edit.lineno - 1] = edit.new
        originals[f] = original
        with open(f, "w", encoding="utf-8", newline="") as fh:
            fh.write("".join(lines))
    return originals


def restore(originals):
    for f, text in originals.items():
        with open(f, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
