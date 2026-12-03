import io
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

HERE = Path(__file__).parent
try:
    import beancount  # noqa: F401
except ImportError:
    sys.path.insert(0, str(HERE / "stub"))
sys.path.insert(0, str(HERE.parent / "src"))

from beanbuckets.cli import rename  # noqa: E402

MAIN = """\
2026-01-01 open Assets:Bank:Savings USD
  buckets: "Rent, Gifts, Travel"
2026-01-01 open Assets:Bank:Checking USD
  buckets: "Travel, Trips"
include "imports.beancount"
"""

IMPORTS = """\
2026-01-02 * "Pay"
  bucket-split: "Rent 461, Gifts 25, Travel 214"
  Assets:Bank:Savings  700.00 USD
  Income:Pay

2026-01-03 * "Tuition"
  bucket: "Travel"
  Assets:Bank:Savings  -214.00 USD
  Expenses:Travel

2026-01-04 * "Other account"
  bucket: "Travel"
  Assets:Bank:Checking  -10.00 USD
  Expenses:Travel

2026-01-05 * "Between accounts"
  Assets:Bank:Savings  -5.00 USD
    bucket: "Travel"
  Assets:Bank:Checking  5.00 USD
    bucket: "Travel"

2026-01-06 custom "bucket-move" Assets:Bank:Savings 20.00 USD
  from: "Gifts"
  to: "Travel"

2026-01-07 custom "bucket-move" Assets:Bank:Checking 20.00 USD
  to: "Travel"
"""


class RenameTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        (self.dir / "main.beancount").write_text(MAIN)
        (self.dir / "imports.beancount").write_text(textwrap.dedent(IMPORTS))
        self.errors = []

    def run_rename(self, old, new, **kw):
        out, err = io.StringIO(), io.StringIO()
        load = lambda path: ([], list(self.errors), {})  # noqa: E731
        code = rename(str(self.dir / "main.beancount"), "Assets:Bank:Savings", old, new,
                      load=load, out=out, err=err, **kw)
        return code, out.getvalue(), err.getvalue()

    def read(self, name):
        return (self.dir / name).read_text()

    def test_rename(self):
        code, out, err = self.run_rename("Travel", "Tuition")
        self.assertEqual(code, 0, err)
        self.assertIn('buckets: "Rent, Gifts, Tuition"', self.read("main.beancount"))
        self.assertIn('buckets: "Travel, Trips"', self.read("main.beancount"))
        imports = self.read("imports.beancount")
        self.assertIn('"Rent 461, Gifts 25, Tuition 214"', imports)
        self.assertIn('bucket: "Tuition"\n  Assets:Bank:Savings  -214.00', imports)
        self.assertIn('bucket: "Travel"\n  Assets:Bank:Checking  -10.00', imports)
        self.assertIn('-5.00 USD\n    bucket: "Tuition"', imports)
        self.assertIn('5.00 USD\n    bucket: "Travel"', imports)
        self.assertIn('to: "Tuition"', imports)
        self.assertIn('Checking 20.00 USD\n  to: "Travel"', imports)

    def test_merge(self):
        code, out, err = self.run_rename("Gifts", "Rent")
        self.assertEqual(code, 0, err)
        self.assertIn('buckets: "Rent, Travel"', self.read("main.beancount"))
        imports = self.read("imports.beancount")
        self.assertIn('"Rent 486, Travel 214"', imports)
        self.assertIn('from: "Rent"', imports)

    def test_merge_drops_moves_within_one_bucket(self):
        code, out, err = self.run_rename("Gifts", "Travel")
        self.assertEqual(code, 0, err)
        imports = self.read("imports.beancount")
        self.assertNotIn("Assets:Bank:Savings 20.00 USD", imports)
        self.assertIn("Assets:Bank:Checking 20.00 USD", imports)

    def test_merge_into_unallocated(self):
        code, out, err = self.run_rename("Travel", "Unallocated")
        self.assertEqual(code, 0, err)
        self.assertIn('buckets: "Rent, Gifts"', self.read("main.beancount"))
        self.assertIn('"Rent 461, Gifts 25, Unallocated 214"', self.read("imports.beancount"))

    def test_dry_run_writes_nothing(self):
        before = self.read("imports.beancount")
        code, out, err = self.run_rename("Travel", "Tuition", dry_run=True)
        self.assertEqual(code, 0)
        self.assertIn("would rename", out)
        self.assertEqual(self.read("imports.beancount"), before)

    def test_refusals(self):
        for old, new in [("Nope", "X"), ("Unallocated", "X"), ("Travel", "Travel"),
                         ("Travel", "bad name")]:
            code, out, err = self.run_rename(old, new)
            self.assertEqual(code, 1, (old, new))
            self.assertIn("nothing changed", err)

    def test_undo_when_errors_go_up(self):
        before = self.read("imports.beancount")
        calls = []

        def load(path):
            calls.append(path)
            return [], ["x"] * len(calls), {}
        out, err = io.StringIO(), io.StringIO()
        code = rename(str(self.dir / "main.beancount"), "Assets:Bank:Savings", "Travel",
                      "Tuition", load=load, out=out, err=err)
        self.assertEqual(code, 1)
        self.assertEqual(self.read("imports.beancount"), before)


if __name__ == "__main__":
    unittest.main()
