# beanbuckets

Buckets for [Beancount](https://github.com/beancount/beancount): split one
account into sub-accounts by purpose, **in memory only**. Your ledger keeps
exactly what the bank sends; with the plugin loaded, Fava shows each bucket as
an ordinary sub-account.

Made for savings buckets that banks show in their own apps but don't send in
their data feeds, but it works on any Assets account.

```beancount
plugin "beanbuckets"

2026-01-01 open Assets:Bank:Savings   USD
  buckets: "Rent, Gifts, Travel"

2026-12-01 * "ACME" "Payroll"
  bucket-split: "Rent 461, Gifts 25, Travel 214"
  Assets:Bank:Savings       700.00 USD
  Income:Salary

2026-12-04 * "Landlord" "December rent"
  bucket: "Rent"
  Assets:Bank:Savings      -461.00 USD
  Expenses:Housing:Rent

2026-12-05 custom "bucket-move" Assets:Bank:Savings 20.00 USD
  from: "Gifts"
  to: "Travel"
```

In Fava, `Assets:Bank:Savings` then has the sub-accounts `Rent` (0.00),
`Gifts` (5.00), `Travel` (234.00) and `Unallocated` (0.00). The bank's
balance assertions on `Assets:Bank:Savings` still pass, because a parent's
balance includes its sub-accounts.

## How it works

- `buckets:` on an Assets account's `open` declares its buckets.
- `bucket:` or `bucket-split:` on a transaction (or on one posting) says where
  that posting's money goes. Splits must add up exactly.
- Anything without bucket metadata goes to `Unallocated`, so every dollar is
  always in exactly one bucket.
- `custom "bucket-move"` moves money between buckets without a bank
  transaction. `from` defaults to `Unallocated`.
- `bucket-overdraft:` on the `open` (`negative`, `unallocated` or `largest`)
  says what happens when a bucket goes below zero. The same key on a
  transaction overrides it once.

Nothing is written to your files. Remove the `plugin` line and the ledger is
back to plain accounts, with the bucket metadata ignored.

Mistakes (an unknown bucket, a split that doesn't add up) show as errors in
Fava and `bean-check`, and that posting goes to `Unallocated`.

## Renaming and merging

```
beanbuckets rename main.beancount Assets:Bank:Savings Travel Vacation
beanbuckets rename main.beancount Assets:Bank:Savings Gifts Rent      # merge
beanbuckets rename -n ...                                             # dry run
```

Rewrites the `buckets:` line, bucket metadata and `bucket-move` directives for
that account. Renaming into an existing bucket (or `Unallocated`) merges the
two. The write is undone if the ledger's error count goes up.

## Install

```
pip install beanbuckets
```

Install it in the same environment as Fava, then add `plugin "beanbuckets"` to
the ledger.

Setting bucket metadata automatically from bank rules: see the `bucket` and
`bucket-split` fields in
[beanbankrules](https://github.com/Couchguylabs/beanbankrules).

See [SPEC.md](SPEC.md) for the details.

## Credits

Built with Claude. I designed it, review every change, and run it on my own books daily.

## License

MIT
