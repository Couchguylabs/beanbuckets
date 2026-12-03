import datetime
import sys
import textwrap
import unittest
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).parent
try:
    import beancount  # noqa: F401
    REAL = True
except ImportError:
    sys.path.insert(0, str(HERE / "stub"))
    REAL = False
sys.path.insert(0, str(HERE.parent / "src"))

from beancount.core import data  # noqa: E402
from beancount.core.amount import Amount  # noqa: E402

from beanbuckets.plugin import buckets  # noqa: E402

D = datetime.date
ACCT = "Assets:Bank:Savings"


def meta(**kw):
    return {"filename": "test.beancount", "lineno": 1, **kw}


def open_(account=ACCT, names="Rent, Gifts, Travel", **kw):
    m = meta(**kw)
    if names is not None:
        m["buckets"] = names
    return data.Open(m, D(2026, 1, 1), account, ["USD"], None)


def posting(account, number, **kw):
    units = Amount(Decimal(number), "USD") if number is not None else None
    return data.Posting(account, units, None, None, None, meta(**kw))


def txn(day, *postings, **kw):
    return data.Transaction(meta(**kw), D(2026, 1, day), "*", None, "t",
                            frozenset(), frozenset(), list(postings))


def move(day, number, account=ACCT, **kw):
    return data.Custom(meta(**kw), D(2026, 1, day), "bucket-move",
                       [account, Amount(Decimal(number), "USD")])


def run(*entries):
    return buckets(list(entries), {})


def totals(entries):
    out = {}
    for e in entries:
        if type(e).__name__ == "Transaction":
            for p in e.postings:
                out[p.account] = out.get(p.account, Decimal(0)) + p.units.number
    return out


def deposit(day, number, **kw):
    return txn(day, posting(ACCT, number), posting("Income:Pay", -Decimal(number)), **kw)


def spend(day, number, **kw):
    return txn(day, posting(ACCT, -Decimal(number)), posting("Expenses:Rent", number), **kw)


class PluginTests(unittest.TestCase):
    def test_no_buckets_is_untouched(self):
        entries = [open_(names=None), deposit(2, "10")]
        out, errors = run(*entries)
        self.assertEqual(out, entries)
        self.assertEqual(errors, [])

    def test_opens_created(self):
        out, errors = run(open_())
        opened = {e.account for e in out if type(e).__name__ == "Open"}
        self.assertEqual(opened, {ACCT, f"{ACCT}:Rent", f"{ACCT}:Gifts",
                                  f"{ACCT}:Travel", f"{ACCT}:Unallocated"})
        self.assertEqual(errors, [])

    def test_single_split_and_untagged(self):
        out, errors = run(
            open_(),
            deposit(2, "700", **{"bucket-split": "Rent 461, Gifts 25, Travel 214"}),
            spend(3, "461", bucket="Rent"),
            deposit(4, "5"))
        t = totals(out)
        self.assertEqual(t[f"{ACCT}:Rent"], 0)
        self.assertEqual(t[f"{ACCT}:Gifts"], 25)
        self.assertEqual(t[f"{ACCT}:Travel"], 214)
        self.assertEqual(t[f"{ACCT}:Unallocated"], 5)
        self.assertNotIn(ACCT, t)                       # parent keeps nothing of its own
        self.assertEqual(sum(v for k, v in t.items() if k.startswith(ACCT)), 244)
        self.assertEqual(errors, [])

    def test_unallocated_can_be_named(self):
        out, errors = run(open_(), deposit(2, "100", **{"bucket-split": "Rent 60, Unallocated 40"}))
        t = totals(out)
        self.assertEqual((t[f"{ACCT}:Rent"], t[f"{ACCT}:Unallocated"]), (60, 40))
        self.assertEqual(errors, [])

    def test_posting_meta_overrides_txn_meta(self):
        t = txn(2, posting(ACCT, "50", bucket="Travel"), posting("Income:Pay", "-50"),
                bucket="Gifts")
        out, errors = run(open_(), t)
        self.assertEqual(totals(out)[f"{ACCT}:Travel"], 50)

    def test_errors_go_to_unallocated(self):
        cases = [
            {"bucket": "Nope"},
            {"bucket-split": "Rent 400, Gifts 25"},          # doesn't add up
            {"bucket-split": "Rent 300, Rent 400"},        # twice
            {"bucket-split": "Rent"},                         # bad format
            {"bucket": "Rent", "bucket-split": "Rent 700"},
        ]
        for kw in cases:
            out, errors = run(open_(), deposit(2, "700", **kw))
            self.assertEqual(totals(out)[f"{ACCT}:Unallocated"], 700, kw)
            self.assertEqual(len(errors), 1, kw)

    def test_two_bucketed_postings_need_posting_meta(self):
        other = "Assets:Bank:Checking"
        entries = [open_(), open_(other, "Home, Trips"),
                   txn(2, posting(ACCT, "-50"), posting(other, "50"), bucket="Rent")]
        out, errors = run(*entries)
        t = totals(out)
        self.assertEqual(t[f"{ACCT}:Unallocated"], -50)
        self.assertEqual(t[f"{other}:Unallocated"], 50)
        self.assertEqual(len(errors), 2)

        entries[-1] = txn(2, posting(ACCT, "-50", bucket="Gifts"),
                          posting(other, "50", bucket="Trips"))
        out, errors = run(*entries)
        t = totals(out)
        self.assertEqual((t[f"{ACCT}:Gifts"], t[f"{other}:Trips"]), (-50, 50))
        self.assertEqual(errors, [])

    def test_move(self):
        out, errors = run(open_(), deposit(2, "100"),
                          move(3, "60", to="Travel"),
                          move(4, "10", **{"from": "Travel", "to": "Gifts"}))
        t = totals(out)
        self.assertEqual((t[f"{ACCT}:Unallocated"], t[f"{ACCT}:Travel"], t[f"{ACCT}:Gifts"]),
                         (40, 50, 10))
        self.assertEqual(errors, [])

    def test_bad_moves_are_skipped(self):
        cases = [move(3, "10", to="Nope"), move(3, "10"),                 # no `to`
                 move(3, "10", **{"from": "Travel", "to": "Travel"}),
                 move(3, "-10", to="Travel"), move(3, "10", account="Assets:Other", to="Travel"),
                 data.Custom(meta(to="Travel"), D(2026, 1, 3), "bucket-move",
                             [ACCT, Amount(Decimal("10"), "EUR")])]
        for m in cases:
            out, errors = run(open_(), deposit(2, "100"), m)
            self.assertEqual(totals(out)[f"{ACCT}:Unallocated"], 100)
            self.assertEqual(len(errors), 1, m.meta)

    def test_overdraft_negative(self):
        out, _ = run(open_(), deposit(2, "100"), spend(3, "30", bucket="Travel"))
        t = totals(out)
        self.assertEqual((t[f"{ACCT}:Travel"], t[f"{ACCT}:Unallocated"]), (-30, 100))

    def test_overdraft_unallocated_partial(self):
        out, _ = run(open_(**{"bucket-overdraft": "unallocated"}),
                     deposit(2, "20"), spend(3, "30", bucket="Travel"))
        t = totals(out)
        self.assertEqual((t[f"{ACCT}:Travel"], t[f"{ACCT}:Unallocated"]), (-10, 0))
        covers = [e for e in out if type(e).__name__ == "Transaction"
                  and e.narration == "Cover overdrawn Travel"]
        self.assertEqual(len(covers), 1)

    def test_overdraft_setting_ignores_case(self):
        out, errors = run(open_(**{"bucket-overdraft": "Unallocated"}),
                          deposit(2, "20"), spend(3, "30", bucket="Travel"))
        self.assertEqual(errors, [])
        self.assertEqual(totals(out)[f"{ACCT}:Travel"], -10)

    def test_overdraft_largest(self):
        out, _ = run(open_(**{"bucket-overdraft": "largest"}),
                     deposit(2, "100", **{"bucket-split": "Rent 60, Gifts 40"}),
                     spend(3, "30", bucket="Travel"))
        t = totals(out)
        self.assertEqual((t[f"{ACCT}:Travel"], t[f"{ACCT}:Rent"], t[f"{ACCT}:Gifts"]),
                         (0, 30, 40))

    def test_overdraft_override_on_txn(self):
        out, _ = run(open_(), deposit(2, "100"),
                     spend(3, "30", bucket="Travel", **{"bucket-overdraft": "unallocated"}))
        t = totals(out)
        self.assertEqual((t[f"{ACCT}:Travel"], t[f"{ACCT}:Unallocated"]), (0, 70))

    def test_unallocated_never_covered(self):
        out, _ = run(open_(**{"bucket-overdraft": "largest"}),
                     deposit(2, "100", bucket="Rent"), spend(3, "30"))
        t = totals(out)
        self.assertEqual((t[f"{ACCT}:Unallocated"], t[f"{ACCT}:Rent"]), (-30, 100))

    def test_bad_declarations(self):
        for kw in [dict(names="Rent, Unallocated"), dict(names="rent"),
                   dict(names="A, A"), dict(account="Expenses:Kids")]:
            out, errors = run(open_(**kw), )
            self.assertEqual(len(errors), 1, kw)
            self.assertEqual(len([e for e in out if type(e).__name__ == "Open"]), 1, kw)

    def test_bad_overdraft_setting(self):
        _, errors = run(open_(**{"bucket-overdraft": "maybe"}))
        self.assertEqual(len(errors), 1)

    def test_pad_goes_to_unallocated(self):
        pad = data.Pad(meta(), D(2026, 1, 1), ACCT, "Equity:Opening")
        check = data.Balance(meta(), D(2026, 1, 5), ACCT, Amount(Decimal("150"), "USD"),
                             None, None)
        out, errors = run(open_(), pad, deposit(2, "100", bucket="Rent"), check)
        self.assertEqual(errors, [])
        self.assertNotIn("Pad", [type(e).__name__ for e in out])
        t = totals(out)
        self.assertEqual((t[f"{ACCT}:Unallocated"], t[f"{ACCT}:Rent"], t["Equity:Opening"]),
                         (50, 100, -50))
        self.assertNotIn(ACCT, t)

    def test_pad_already_done_by_beancount(self):
        pad = data.Pad(meta(), D(2026, 1, 1), ACCT, "Equity:Opening")
        padding = txn(1, posting(ACCT, "50"), posting("Equity:Opening", "-50"))
        check = data.Balance(meta(), D(2026, 1, 5), ACCT, Amount(Decimal("150"), "USD"),
                             None, None)
        out, errors = run(open_(), pad, padding, deposit(2, "100", bucket="Rent"), check)
        t = totals(out)
        self.assertEqual((t[f"{ACCT}:Unallocated"], t["Equity:Opening"]), (50, -50))

    def test_pad_feeds_overdraft_cover(self):
        pad = data.Pad(meta(), D(2026, 1, 1), ACCT, "Equity:Opening")
        check = data.Balance(meta(), D(2026, 1, 5), ACCT, Amount(Decimal("70"), "USD"),
                             None, None)
        out, _ = run(open_(**{"bucket-overdraft": "unallocated"}), pad,
                     spend(3, "30", bucket="Rent"), check)
        t = totals(out)
        self.assertEqual((t[f"{ACCT}:Rent"], t[f"{ACCT}:Unallocated"]), (0, 70))

    def test_close_follows_parent(self):
        close = data.Close(meta(), D(2026, 6, 1), ACCT)
        out, _ = run(open_(), close)
        closed = {e.account for e in out if type(e).__name__ == "Close"}
        self.assertIn(f"{ACCT}:Unallocated", closed)
        self.assertEqual(len(closed), 5)


@unittest.skipUnless(REAL, "needs the real beancount")
class LoaderTests(unittest.TestCase):
    """End to end through beancount's loader: plugin order, pads and balance checks."""

    def load(self, text, plugin=True):
        import tempfile
        from beancount import loader
        path = Path(tempfile.mkdtemp()) / "main.beancount"
        head = 'plugin "beanbuckets"\n' if plugin else ""
        path.write_text(head + textwrap.dedent(text))
        return loader.load_file(str(path))

    LEDGER = """\
        2026-01-01 open Assets:Bank:Savings USD
          buckets: "Rent, Travel"
        2026-01-01 open Equity:Opening USD
        2026-01-01 open Income:Pay USD
        2026-01-01 open Expenses:Rent USD
        2026-01-01 pad Assets:Bank:Savings Equity:Opening
        2026-01-02 balance Assets:Bank:Savings 100.00 USD
        2026-01-03 * "Pay"
          bucket-split: "Rent 60, Travel 40"
          Assets:Bank:Savings 100.00 USD
          Income:Pay
        2026-01-04 * "Rent"
          bucket: "Rent"
          Assets:Bank:Savings -60.00 USD
          Expenses:Rent
        2026-01-05 custom "bucket-move" Assets:Bank:Savings 50.00 USD
          to: "Travel"
        2026-01-06 balance Assets:Bank:Savings 140.00 USD
        2026-01-06 balance Assets:Bank:Savings:Travel 90.00 USD
        """

    def test_with_plugin(self):
        entries, errors, _ = self.load(self.LEDGER)
        self.assertEqual(errors, [])
        t = totals(entries)
        self.assertNotIn("Assets:Bank:Savings", t)        # pads included: nothing on the parent
        self.assertEqual(t["Assets:Bank:Savings:Unallocated"], Decimal("50.00"))

    def test_without_plugin(self):
        entries, errors, _ = self.load(self.LEDGER.replace(
            "        2026-01-06 balance Assets:Bank:Savings:Travel 90.00 USD\n", ""), plugin=False)
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
