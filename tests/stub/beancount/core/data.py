"""Same class and field names as beancount.core.data, for the entries the plugin uses."""
from collections import namedtuple

Open = namedtuple("Open", "meta date account currencies booking")
Close = namedtuple("Close", "meta date account")
Transaction = namedtuple("Transaction", "meta date flag payee narration tags links postings")
Posting = namedtuple("Posting", "account units cost price flag meta")
Custom = namedtuple("Custom", "meta date type values")
Balance = namedtuple("Balance", "meta date account amount tolerance diff_amount")
Pad = namedtuple("Pad", "meta date account source_account")
