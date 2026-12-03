# beanbuckets spec

A Beancount plugin that splits one real account into **buckets** (sub-accounts)
**in memory only**, from metadata. The ledger's transactions stay exactly as the
bank feed sends them; Fava shows the buckets as ordinary sub-accounts. Made for
banks that offer savings buckets the bank feed doesn't report, but it works on
any Assets account.

## Goals

- The ledger files never contain bucket accounts, and never contain transactions
  the bank didn't send. Postings stay on the real account, exactly as imported.
- **Every dollar is accounted for.** Each bucketed account's balance is always
  split across its buckets plus `Unallocated`, with nothing left over.
- Buckets are declared as metadata on the real account's `open`, and assigned
  with metadata.
- With the plugin loaded, Fava shows each bucket as a sub-account: balances,
  registers, charts and queries all work, with no extension page.
- Without the plugin, the ledger is unchanged and still valid; the bucket
  metadata is ignored.
- Bank balance assertions keep passing, because a parent account's balance
  includes its sub-accounts.

## Non-goals

- Not a budget (no monthly envelopes, no targets). Buckets are where money
  sits, not what you plan to spend.
- No categorization. Setting bucket metadata automatically is a job for a rules
  tool such as beanbankrules (see the last section).
- No bucket data from the bank. The bank's bucket balances aren't in the feed;
  checking them against the bank is manual.
- No handling of transactions from before the plugin was turned on. Untagged
  history just sits in `Unallocated`.

## Ledger syntax

### Declaring buckets

On the real account's `open`:

```beancount
2026-01-01 open Assets:Bank:Savings   USD
  buckets: "Rent, Gifts, Travel"
```

- Comma-separated names. Each must be a valid account-name component (starts
  with a capital letter or digit; letters, digits and hyphens).
- `Unallocated` is reserved and always exists.
- Only accounts with a `buckets:` line are touched.
- **Assets accounts only** in v1. Splitting Expenses or Income is
  categorization, and Liabilities and Equity have no clear use; those are left
  out rather than half-supported.

### Assigning a posting to one bucket

```beancount
2026-12-04 * "Landlord"
  bucket: "Rent"
  Assets:Bank:Savings      -461.00 USD
  Expenses:Housing:Rent
```

### Splitting a posting across buckets

```beancount
2026-12-01 * "ACME"
  bucket-split: "Rent 461, Gifts 25, Travel 214"
  Assets:Bank:Savings       700.00 USD
  Income:Salary
```

- Amounts are positive; each piece takes the posting's sign and currency.
- Amounts must add up exactly to the posting's amount. The plugin only takes
  exact amounts (no remainders or percentages); a rules tool works those out
  before the metadata is written.
- `Unallocated` can be named in `bucket` and `bucket-split` like any other
  bucket (merging a bucket into `Unallocated` with the rename command relies on
  this).

### Transaction vs posting metadata

- **Transaction-level** `bucket` / `bucket-split` applies to the one posting on
  a bucketed account. If the transaction has more than one such posting (for
  example a transfer between two bucketed accounts), transaction-level metadata
  is an error.
- **Posting-level** metadata applies to that posting only and overrides the
  transaction's.

### Moving money between buckets

Moving money between buckets isn't a bank transaction, so it isn't written as
one. It's a `custom` directive:

```beancount
2026-12-03 custom "bucket-move" Assets:Bank:Savings 50.00 USD
  from: "Gifts"
  to: "Travel"
```

- `from` and `to` must be buckets of that account; `from` defaults to
  `Unallocated` when left out.
- The amount is positive, in one of the account's currencies.
- The plugin turns it into an in-memory transaction between the two bucket
  accounts. It nets to zero on the real account, so the bank balance is
  unchanged.

The same directive sets the starting split at the book's start: move the
opening balance from `Unallocated` into the buckets.

### Turning it on

```beancount
plugin "beanbuckets"
```

## Behavior (in memory, at load time)

For each account with `buckets:`:

1. Create an `open` for `<account>:<Bucket>` for each bucket, plus
   `<account>:Unallocated`, dated the same as the account's `open`, with the
   same currencies. (An account of that name that's already open is left as is.)
2. If the account is closed, close its bucket accounts on the same date.
3. Every posting on the account moves to a bucket account:
   - `bucket: "X"` → `<account>:X`
   - `bucket-split` → one posting per bucket, with those amounts
   - no bucket metadata → `<account>:Unallocated`
4. Each `bucket-move` becomes a transaction from `<account>:<from>` to
   `<account>:<to>`.
5. The real account ends up with no postings of its own, so its total in Fava
   is exactly the sum of its buckets, and `Unallocated` shows anything not yet
   put in a bucket.

Other postings in the transaction aren't touched. Metadata on a moved posting
is copied to every piece.

### Pads and balance checks

Depending on the version, Beancount runs `pad` before or after plugins. If it
ran after, the padding would land on the real account, outside every bucket.
So for a bucketed account the plugin does the padding itself:

- For each `pad` on a bucketed account, it works out the difference to the next
  `balance` on that account (counting the account and all its buckets), puts
  that amount in `Unallocated`, and removes the `pad` so Beancount doesn't pad
  it again. The padding transaction looks like Beancount's own (flag `P`).
- If Beancount already padded before the plugin ran, that padding is counted,
  the difference is zero, and nothing more is added.
- Balance assertions on the real account are checked against the parent total,
  which includes all buckets. They pass exactly as they would without the
  plugin.
- A balance assertion on a bucket account itself is allowed, for checking a
  bucket against the bank by hand.

The loader tests check that nothing is left on the real account with the
installed Beancount version.

## Overdrawn buckets

A bucket can go below zero, for example when a payment posts before the deposit
that funds it. What happens then is a setting on the account's `open`:

```beancount
2026-01-01 open Assets:Bank:Savings   USD
  buckets: "Rent, Gifts, Travel"
  bucket-overdraft: "unallocated"
```

- `negative` (default): the bucket goes below zero and stays there until money
  comes in. Nothing is moved.
- `unallocated`: the plugin covers the shortfall from `Unallocated`.
- `largest`: the plugin covers it from the bucket with the most money at that
  moment (ties go to the one listed first in `buckets:`).

The value ignores case, so `"Unallocated"` works the same as `"unallocated"`.
The same key on a transaction or posting overrides the account's setting for
that one posting.

How covering works:

- Postings are processed in date order, so each check uses the bucket balances
  as of that posting.
- The cover is an in-memory transfer dated with the posting and narrated
  "Cover overdrawn <Bucket>", so it shows in the bucket's register in Fava.
  Nothing is written to the ledger.
- Only the shortfall is moved, never more. If the source doesn't have enough,
  it moves what it has and the rest stays negative. The source itself is never
  taken below zero.
- `Unallocated` going negative isn't covered by anything; it just shows as
  negative.
- `bucket-move` directives are never covered; they're explicit.
- Covered money doesn't move back on its own when the bucket's deposit arrives
  later. Moving it back is a `bucket-move`, or a rule's `bucket-split`, by
  design.

## Renaming and merging buckets

The plugin never renames anything on its own: a name in metadata that isn't in
the account's `buckets:` list is an error. Renaming is done with a command that
rewrites the ledger files:

```
beanbuckets rename LEDGER ACCOUNT OLD NEW [-n]
```

- Rewrites the `buckets:` line on that account's `open`, every `bucket:` and
  `bucket-split:` on that account's postings, and every `bucket-move`
  `from`/`to` for that account.
- If `NEW` is already a bucket (or is `Unallocated`), it's a **merge**: `OLD`'s
  history and balance move into `NEW`, and `OLD` comes off the list. Split
  pieces that end up naming the same bucket are added together, and moves that
  end up from and to the same bucket are removed. This is also how a bucket is
  removed.
- `-n` shows the changes without writing. The write is undone if the ledger's
  error count goes up. Git is handled outside the command.
- `Unallocated` can't be renamed.

## Errors

Each is reported as a Beancount error, so it shows in Fava and `bean-check`.
The posting it's about goes to `Unallocated`, so every dollar is still
accounted for; loading never stops.

- Bucket name not in that account's `buckets:` list.
- `bucket-split` that doesn't add up to the posting, has a bad format, or names
  a bucket twice.
- Both `bucket` and `bucket-split` on the same posting.
- Transaction-level metadata on a transaction with more than one bucketed
  posting.
- `bucket-move` on an account without buckets, with an unknown bucket, a
  non-positive amount, a currency the account doesn't hold, a missing `to`, or
  `from` equal to `to` (the move is skipped).
- Bucket metadata on a posting held at cost or with a price (investment lots);
  not supported in v1.
- Invalid or reserved bucket name in `buckets:` (the account is left alone).
- `bucket-overdraft` set to anything other than `negative`, `unallocated` or
  `largest` (treated as `negative`, or the account's setting for a
  transaction-level override).
- `buckets:` on an account that isn't under `Assets` (the account is left
  alone).

## beanbankrules integration

beanbankrules has two optional rule fields that only write transaction
metadata:

- `bucket: "Rent"` → writes `bucket: "Rent"`
- `bucket-split:` → writes `bucket-split:` with exact amounts

In rules, `bucket-split` can also use percentages and one remainder, because
the bank amount isn't always the same. The rule works out exact amounts from
the transaction's bank amount and writes those, so the plugin only ever sees
exact numbers:

- Fixed: `"Rent 461, Gifts 25, Travel 214"`
- Remainder: `"Rent 461, Gifts 25, Travel *"`, where `Travel` gets whatever is
  left. At most one `*`.
- Percentages: `"Rent 70%, Travel *"`, rounded to the cent. Without a `*`, the
  percentages must total 100% and the rounding difference goes to the last
  bucket listed.
- Mixed: `"Gifts 25, Rent 70%, Travel *"`. Fixed amounts come off first;
  percentages apply to what's left.

```beancount
2026-01-01 custom "bankrule" Income:Salary
  match: "ACME PAYROLL*"
  account: "Assets:Bank:Savings"
  direction: "in"
  bucket-split: "Rent 461, Gifts 25, Travel 214"
  name: "Payroll to savings buckets"
```

If a transaction has no account with `buckets:`, the bucket fields are ignored
and the rule categorizes as usual. beanbankrules doesn't depend on beanbuckets:
without the plugin, the metadata is just written and ignored.

## Packaging

- Its own package, `beanbuckets`, separate from beanbankrules, so either can be
  used without the other.
- Plugin entry point: module `beanbuckets` with `__plugins__ = ["buckets"]`.
- Command: `beanbuckets rename`.
- No configuration string in v1.
