"""
Stage 1: the detection rules.

Two simple threshold rules, plain Python with no AI:

  LARGE_SIZE           the trade is far bigger than the trader's normal size
  PRE_ANNOUNCEMENT     the trade is in a stock shortly before news about it

These are deliberately cheap and fast. They run on every trade, and
only the trades that break a rule go on to the (slower, more expensive)
AI agents. That split is how real surveillance systems are built.
"""

import csv
from datetime import datetime, timedelta
from pathlib import Path

DATA_DIR = Path(__file__).parent / "data"

# Thresholds. Change these and rerun to see how the alert count moves.
SIZE_MULTIPLE = 5                         # flag trades over 5x the trader's average
ANNOUNCEMENT_WINDOW = timedelta(hours=2)  # flag trades up to 2 hours before news


def load_baselines():
    """trader_id -> {'avg_quantity': int, 'usual_instruments': [..]}"""
    baselines = {}
    with open(DATA_DIR / "baselines.csv", newline="") as f:
        for row in csv.DictReader(f):
            baselines[row["trader_id"]] = {
                "avg_quantity": int(row["avg_quantity"]),
                "usual_instruments": row["usual_instruments"].split(";"),
            }
    return baselines


def load_announcements():
    with open(DATA_DIR / "announcements.csv", newline="") as f:
        return [
            {**row, "time": datetime.fromisoformat(row["time"])}
            for row in csv.DictReader(f)
        ]


BASELINES = load_baselines()
ANNOUNCEMENTS = load_announcements()


def check_large_size(trade):
    baseline = BASELINES.get(trade["trader_id"])
    if not baseline:
        return None
    multiple = trade["quantity"] / baseline["avg_quantity"]
    if multiple > SIZE_MULTIPLE:
        return {
            "rule": "LARGE_SIZE",
            "detail": f"Quantity {trade['quantity']:,} is {multiple:.1f}x the trader's "
                      f"average of {baseline['avg_quantity']:,}",
        }
    return None


def check_pre_announcement(trade):
    trade_time = datetime.fromisoformat(trade["time"])
    for news in ANNOUNCEMENTS:
        if news["instrument"] != trade["instrument"]:
            continue
        gap = news["time"] - trade_time
        if timedelta(0) < gap <= ANNOUNCEMENT_WINDOW:
            minutes = int(gap.total_seconds() // 60)
            return {
                "rule": "PRE_ANNOUNCEMENT",
                "detail": f"Traded {minutes} minutes before: {news['headline']}",
            }
    return None


RULES = [check_large_size, check_pre_announcement]


def check_trade(trade):
    """Run every rule on one trade. Returns a list of the rules it broke (may be empty)."""
    return [hit for rule in RULES if (hit := rule(trade))]

def trader_unknown(trade):
    if trade["trader_id"] not in BASELINES:
        return {
            "rule": "TRADER_UNKNOWN",
            "detail": f"Trader {trade['trader_id']} is unknown",
        }
    return None

RULES.append(trader_unknown)