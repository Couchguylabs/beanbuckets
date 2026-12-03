"""Split an account into buckets, in memory only.

The ledger's transactions stay exactly as the bank sent them. At load time this
plugin moves each posting on a bucketed account into a sub-account per bucket,
so Fava shows the buckets as ordinary accounts. See SPEC.md.
"""
import re
from collections import defaultdict, namedtuple
from decimal import Decimal, InvalidOperation

from beancount.core import data
from beancount.core.amount import Amount

UNALLOCATED = "Unallocated"
MOVE = "bucket-move"
MODES = ("negative", "unallocated", "largest")
GENERATED = {"filename": "<beanbuckets>", "lineno": 0}
NAME = re.compile(r"^[A-Z0-9][A-Za-z0-9-]*$")

BucketError = namedtuple("BucketError", "source message entry")


class Problem(Exception):
    pass


class Bucketed:
    """One account with buckets: its names (in order) and overdraft mode."""

    def __init__(self, account, names, mode, currencies=None):
        self.account = account
        self.currencies = currencies
        self.names = names
        self.mode = mode

    def sub(self, name):
        return f"{self.account}:{name}"

    def all_names(self):
        return self.names + [UNALLOCATED]


def _lower(value):
    """Overdraft settings ignore case: "Unallocated" and "unallocated" are the same."""
    return value.lower() if isinstance(value, str) else value


def _kind(entry):
    return type(entry).__name__


def _meta(meta):
    return dict(meta) if meta else {}


def _parse_names(raw):
    if not isinstance(raw, str):
        raise Problem("`buckets` must be text in quotes")
    names = [n.strip() for n in raw.split(",")]
    if not names or any(not n for n in names):
        raise Problem(f"`buckets` has an empty name: {raw!r}")
    for n in names:
        if n == UNALLOCATED:
            raise Problem(f"`{UNALLOCATED}` is reserved and always exists")
        if not NAME.match(n):
            raise Problem(f"bucket name {n!r} isn't a valid account name part")
    if len(set(names)) != len(names):
        raise Problem(f"`buckets` lists a name twice: {raw!r}")
    return names


def parse_split(raw, names):
    """'Rent 461, Gifts 25' -> [('Rent', Decimal('461')), ...]."""
    if not isinstance(raw, str):
        raise Problem("`bucket-split` must be text in quotes")
    pieces = []
    for part in raw.split(","):
        bits = part.split()
        if len(bits) != 2:
            raise Problem(f"`bucket-split` piece {part.strip()!r} should be `Name amount`")
        name, number = bits
        try:
            number = Decimal(number)
        except InvalidOperation:
            raise Problem(f"`bucket-split` amount {bits[1]!r} isn't a number") from None
        if number <= 0:
            raise Problem(f"`bucket-split` amount for {name} must be more than 0")
        if name not in names and name != UNALLOCATED:
            raise Problem(f"bucket {name!r} isn't in this account's buckets")
        pieces.append((name, number))
    if len({n for n, _ in pieces}) != len(pieces):
        raise Problem("`bucket-split` names a bucket twice")
    return pieces


def _config(entries, errors):
    """Accounts with valid `buckets:` metadata."""
    config = {}
    for entry in entries:
        if _kind(entry) != "Open" or "buckets" not in (entry.meta or {}):
            continue
        try:
            if not entry.account.startswith("Assets:"):
                raise Problem("buckets are only supported on Assets accounts")
            names = _parse_names(entry.meta["buckets"])
        except Problem as exc:
            errors.append(BucketError(entry.meta, f"{entry.account}: {exc}; left as is", entry))
            continue
        mode = _lower(entry.meta.get("bucket-overdraft", "negative"))
        if mode not in MODES:
            errors.append(BucketError(
                entry.meta, f"{entry.account}: bucket-overdraft {mode!r} must be one of "
                f"{', '.join(MODES)}; using negative", entry))
            mode = "negative"
        config[entry.account] = Bucketed(entry.account, names, mode, entry.currencies)
    return config


def _mode(bucketed, txn_meta, posting_meta, errors, entry):
    mode = _lower(posting_meta.get("bucket-overdraft",
                                   txn_meta.get("bucket-overdraft", bucketed.mode)))
    if mode not in MODES:
        errors.append(BucketError(entry.meta, f"bucket-overdraft {mode!r} must be one of "
                                  f"{', '.join(MODES)}; using the account's", entry))
        return bucketed.mode
    return mode


def _pieces(bucketed, posting, txn_meta, shared, entry, errors):
    """Which buckets a posting goes to: [(name, signed number)]."""
    number, pmeta = posting.units.number, _meta(posting.meta)
    own = "bucket" in pmeta or "bucket-split" in pmeta
    source = pmeta if own else txn_meta
    try:
        if not own and shared and ("bucket" in txn_meta or "bucket-split" in txn_meta):
            raise Problem("this transaction has more than one bucketed posting; "
                          "put `bucket`/`bucket-split` on the posting")
        if "bucket" in source and "bucket-split" in source:
            raise Problem("has both `bucket` and `bucket-split`")
        if posting.cost is not None or posting.price is not None:
            if "bucket" in source or "bucket-split" in source:
                raise Problem("buckets don't support postings with a cost or price")
            return [(UNALLOCATED, number)]
        if "bucket" in source:
            name = source["bucket"]
            if name not in bucketed.all_names():
                raise Problem(f"bucket {name!r} isn't in {bucketed.account}'s buckets")
            return [(name, number)]
        if "bucket-split" in source:
            pieces = parse_split(source["bucket-split"], bucketed.names)
            total = sum(n for _, n in pieces)
            if total != abs(number):
                raise Problem(f"`bucket-split` adds up to {total}, not {abs(number)}")
            sign = 1 if number > 0 else -1
            return [(name, sign * n) for name, n in pieces]
    except Problem as exc:
        errors.append(BucketError(entry.meta, f"{bucketed.account}: {exc}; "
                                  f"put in {UNALLOCATED}", entry))
    return [(UNALLOCATED, number)]


def _cover(bucketed, name, currency, mode, balances, date):
    """A transfer that covers a negative bucket, or None."""
    short = -balances[(bucketed.sub(name), currency)]
    if short <= 0 or mode == "negative" or name == UNALLOCATED:
        return None
    if mode == "unallocated":
        source = UNALLOCATED
    else:
        others = [n for n in bucketed.all_names() if n != name]
        source = max(others, key=lambda n: (balances[(bucketed.sub(n), currency)],
                                            -others.index(n)))
    available = balances[(bucketed.sub(source), currency)]
    amount = min(short, available)
    if amount <= 0:
        return None
    return _transfer(bucketed, source, name, amount, currency, date,
                     f"Cover overdrawn {name}", balances)


def _transfer(bucketed, source, target, amount, currency, date, narration, balances):
    postings = [
        data.Posting(bucketed.sub(source), Amount(-amount, currency), None, None, None,
                     dict(GENERATED)),
        data.Posting(bucketed.sub(target), Amount(amount, currency), None, None, None,
                     dict(GENERATED)),
    ]
    balances[(bucketed.sub(source), currency)] -= amount
    balances[(bucketed.sub(target), currency)] += amount
    return data.Transaction(dict(GENERATED), date, "*", None, narration,
                            frozenset(), frozenset(), postings)


def _move(entry, config, balances, errors):
    """A `bucket-move` directive -> the transfer it stands for, or None."""
    values = [getattr(v, "value", v) for v in entry.values]
    try:
        if len(values) != 2 or not isinstance(values[0], str) \
                or not hasattr(values[1], "currency"):
            raise Problem('expected: custom "bucket-move" ACCOUNT AMOUNT CURRENCY')
        account, amount = values
        bucketed = config.get(account)
        if bucketed is None:
            raise Problem(f"{account} has no buckets")
        meta = entry.meta or {}
        source = meta.get("from", UNALLOCATED)
        target = meta.get("to")
        if target is None:
            raise Problem("needs `to`")
        for name in (source, target):
            if name not in bucketed.all_names():
                raise Problem(f"bucket {name!r} isn't in {account}'s buckets")
        if source == target:
            raise Problem("`from` and `to` are the same bucket")
        if amount.number is None or amount.number <= 0:
            raise Problem("the amount must be more than 0")
        currencies = getattr(bucketed, "currencies", None)
        if currencies and amount.currency not in currencies:
            raise Problem(f"{account} doesn't hold {amount.currency}")
    except Problem as exc:
        errors.append(BucketError(entry.meta, f"bucket-move skipped: {exc}", entry))
        return None
    narration = f"Move {source} to {target}"
    return _transfer(bucketed, source, target, amount.number, amount.currency,
                     entry.date, narration, balances)


def _pad_amounts(entries, config):
    """Padding for each `pad` on a bucketed account: id(pad) -> (Amount, Balance).

    Beancount may run its `pad` step after plugins, which would put the padding on
    the real account where no bucket can see it. So the plugin works out the
    padding itself and puts it in Unallocated. The bucketed account's total is the
    same with or without buckets, so it's worked out from the account and all its
    sub-accounts. If Beancount already padded (pad ran before plugins), that
    padding is in the total and nothing more is added.
    """
    pads = sorted((e for e in entries if _kind(e) == "Pad" and e.account in config),
                  key=lambda e: e.date)
    if not pads:
        return {}
    checks = sorted((e for e in entries if _kind(e) == "Balance" and e.account in config),
                    key=lambda e: e.date)
    result, added = {}, []
    for pad in pads:
        check = next((b for b in checks if b.account == pad.account and b.date > pad.date), None)
        if check is None:
            continue                                  # unused pad: let Beancount report it
        if any(p is not pad and p.account == pad.account and pad.date < p.date < check.date
               for p in pads):
            continue                                  # a later pad covers this check
        account, currency = pad.account, check.amount.currency
        total = Decimal(0)
        for e in entries:
            if _kind(e) != "Transaction" or e.date >= check.date:
                continue
            for p in e.postings:
                if ((p.account == account or p.account.startswith(account + ":"))
                        and p.units is not None and p.units.currency == currency):
                    total += p.units.number
        total += sum(n for a, c, d, n in added if a == account and c == currency
                     and d < check.date)
        diff = check.amount.number - total
        result[id(pad)] = (Amount(diff, currency), check)
        added.append((account, currency, pad.date, diff))
    return result


def buckets(entries, options_map, config_str=None):
    """The plugin: returns (entries, errors)."""
    errors = []
    config = _config(entries, errors)
    if not config:
        return entries, errors

    existing = {e.account for e in entries if _kind(e) == "Open"}
    pads = _pad_amounts(entries, config)
    balances = defaultdict(Decimal)
    out = []
    for entry in entries:
        kind = _kind(entry)

        if kind == "Pad" and id(entry) in pads:
            amount, check = pads[id(entry)]
            if amount.number != 0:
                bucketed = config[entry.account]
                sub = bucketed.sub(UNALLOCATED)
                narration = (f"(Padding inserted for Balance of {check.amount.number} "
                             f"{check.amount.currency} for difference {amount.number} "
                             f"{amount.currency})")
                out.append(data.Transaction(
                    _meta(entry.meta), entry.date, "P", None, narration, frozenset(),
                    frozenset(),
                    [data.Posting(sub, amount, None, None, None, _meta(entry.meta)),
                     data.Posting(entry.source_account, Amount(-amount.number, amount.currency),
                                  None, None, None, _meta(entry.meta))]))
                balances[(sub, amount.currency)] += amount.number
            continue                                  # replaced by the padding above

        if kind == "Open" and entry.account in config:
            out.append(entry)
            bucketed = config[entry.account]
            for name in bucketed.all_names():
                sub = bucketed.sub(name)
                if sub not in existing:
                    out.append(data.Open(dict(GENERATED), entry.date, sub,
                                         entry.currencies, entry.booking))
            continue

        if kind == "Close" and entry.account in config:
            out.append(entry)
            for name in config[entry.account].all_names():
                out.append(data.Close(dict(GENERATED), entry.date,
                                      config[entry.account].sub(name)))
            continue

        if kind == "Custom" and entry.type == MOVE:
            out.append(entry)
            move = _move(entry, config, balances, errors)
            if move is not None:
                out.append(move)
            continue

        if kind != "Transaction" or not any(p.account in config for p in entry.postings):
            out.append(entry)
            continue

        txn_meta = _meta(entry.meta)
        bucketed_postings = [p for p in entry.postings if p.account in config]
        shared = len(bucketed_postings) > 1
        postings, touched = [], []
        for posting in entry.postings:
            bucketed = config.get(posting.account)
            if bucketed is None or posting.units is None or posting.units.number is None:
                postings.append(posting)
                continue
            currency = posting.units.currency
            mode = _mode(bucketed, txn_meta, _meta(posting.meta), errors, entry)
            for name, number in _pieces(bucketed, posting, txn_meta, shared, entry, errors):
                postings.append(posting._replace(account=bucketed.sub(name),
                                                 units=Amount(number, currency),
                                                 meta=_meta(posting.meta)))
                balances[(bucketed.sub(name), currency)] += number
                touched.append((bucketed, name, currency, mode))
        out.append(entry._replace(postings=postings))

        for bucketed, name, currency, mode in touched:
            cover = _cover(bucketed, name, currency, mode, balances, entry.date)
            if cover is not None:
                out.append(cover)

    return out, errors
