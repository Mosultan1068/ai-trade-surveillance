"""
Stage 1: the trade feed.

Replays trades from data/trades.csv one at a time, as if they were
arriving live from an order management system. In stage 5 this file
is replaced by trades landing in S3.
"""

import csv
import time
from pathlib import Path

TRADES_FILE = Path(__file__).parent / "data" / "trades.csv"


def trade_feed(delay_seconds=0.0):
    """
    Yield one trade at a time.

    A generator (the 'yield' keyword) hands back trades one by one
    instead of loading them all at once, which is how a real stream behaves.
    delay_seconds slows the replay down so you can watch it.
    """
    with open(TRADES_FILE, newline="") as f:
        for row in csv.DictReader(f):
            row["quantity"] = int(row["quantity"])
            row["price"] = float(row["price"])
            yield row
            if delay_seconds:
                time.sleep(delay_seconds)
