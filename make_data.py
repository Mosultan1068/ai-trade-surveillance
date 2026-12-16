"""
Stage 1: create the simulated data.

Run this once. It writes three CSV files into the data/ folder:

  trades.csv         about 200 trades during one trading day
  baselines.csv      each trader's normal behaviour (average size, usual instruments)
  announcements.csv  company news released during the day

A few suspicious trades are planted on purpose so the rules have
something to find. The random seed is fixed, so you get the same
data every time you run it.
"""

import csv
import random
from datetime import datetime, timedelta
from pathlib import Path

random.seed(42)  # fixed seed = same data every run

DATA_DIR = Path(__file__).parent / "data"
DATA_DIR.mkdir(exist_ok=True)

TRADING_DAY = datetime(2026, 9, 14)  # a Monday
MARKET_OPEN = TRADING_DAY.replace(hour=8, minute=0)
MARKET_CLOSE = TRADING_DAY.replace(hour=16, minute=30)

# Each trader has a normal trade size and a few instruments they usually trade.
TRADERS = {
    "T001": {"avg_quantity": 1000, "usual_instruments": ["VOD", "BARC"]},
    "T002": {"avg_quantity": 5000, "usual_instruments": ["BP", "SHEL"]},
    "T003": {"avg_quantity": 800, "usual_instruments": ["AZN", "GSK"]},
    "T004": {"avg_quantity": 2500, "usual_instruments": ["HSBA", "LLOY"]},
    "T005": {"avg_quantity": 1500, "usual_instruments": ["RIO", "GLEN"]},
}

# Rough share prices in pence, so the trades look realistic.
REFERENCE_PRICES = {
    "VOD": 72, "BARC": 280, "BP": 465, "SHEL": 2700, "AZN": 10500,
    "GSK": 1500, "HSBA": 650, "LLOY": 51, "RIO": 4800, "GLEN": 420,
}

# Company news released during the day.
ANNOUNCEMENTS = [
    {"instrument": "AZN", "time": TRADING_DAY.replace(hour=14, minute=0),
     "headline": "AstraZeneca announces positive phase 3 trial results"},
    {"instrument": "LLOY", "time": TRADING_DAY.replace(hour=11, minute=30),
     "headline": "Lloyds announces acquisition of a fintech lender"},
]


# Outcomes of earlier alerts (used from stage 2: the agent can look these up).
PAST_CASES = [
    {"case_id": "C-0101", "trader_id": "T004", "instrument": "LLOY", "date": "2026-06-03",
     "rule": "PRE_ANNOUNCEMENT", "outcome": "Closed - false positive",
     "analyst_note": "Trader is the desk's regular LLOY market maker and trades it most of the day."},
    {"case_id": "C-0102", "trader_id": "T004", "instrument": "HSBA", "date": "2026-07-21",
     "rule": "LARGE_SIZE", "outcome": "Closed - false positive",
     "analyst_note": "Documented client facilitation order."},
    {"case_id": "C-0103", "trader_id": "T001", "instrument": "BARC", "date": "2026-08-11",
     "rule": "LARGE_SIZE", "outcome": "Escalated - STOR filed",
     "analyst_note": "Very large buy ahead of results with no client instruction on file."},
    {"case_id": "C-0104", "trader_id": "T003", "instrument": "AZN", "date": "2026-05-14",
     "rule": "PRE_ANNOUNCEMENT", "outcome": "Closed - false positive",
     "analyst_note": "Routine sector trading; sold ahead of positive news, the opposite of what insider dealing would suggest."},
]


def random_time():
    """A random moment between market open and close."""
    seconds = int((MARKET_CLOSE - MARKET_OPEN).total_seconds())
    return MARKET_OPEN + timedelta(seconds=random.randint(0, seconds))


def normal_trade(trader_id):
    """A trade that looks like the trader's usual behaviour."""
    profile = TRADERS[trader_id]
    quantity = int(random.gauss(profile["avg_quantity"], profile["avg_quantity"] * 0.25))
    instrument = random.choice(profile["usual_instruments"])
    return {
        "trader_id": trader_id,
        "instrument": instrument,
        "side": random.choice(["BUY", "SELL"]),
        "quantity": max(quantity, 50),
        "price": round(REFERENCE_PRICES[instrument] * random.uniform(0.98, 1.02), 2),
        "time": random_time(),
    }


def build_trades():
    trades = [normal_trade(random.choice(list(TRADERS))) for _ in range(195)]

    # Planted suspicious trades (these are what the rules should catch).
    planted = [
        # 1. Far larger than T001's usual size (about 12 times normal).
        {"trader_id": "T001", "instrument": "VOD", "side": "BUY", "quantity": 12000,
         "price": 72.15, "time": TRADING_DAY.replace(hour=10, minute=12)},
        # 2. T004 buys LLOY 40 minutes before the acquisition news.
        {"trader_id": "T004", "instrument": "LLOY", "side": "BUY", "quantity": 2600,
         "price": 51.30, "time": TRADING_DAY.replace(hour=10, minute=50)},
        # 3. T005 buys AZN, which it never normally trades, an hour before
        #    the trial results, and in a large size. Breaks both rules.
        {"trader_id": "T005", "instrument": "AZN", "side": "BUY", "quantity": 9000,
         "price": 10450.00, "time": TRADING_DAY.replace(hour=13, minute=5)},
        # 4. T002 trades a big size but only about 2.4 times normal:
        #    should NOT be caught by a 5x threshold (a near miss).
        {"trader_id": "T002", "instrument": "BP", "side": "SELL", "quantity": 12000,
         "price": 465.20, "time": TRADING_DAY.replace(hour=15, minute=40)},
        # 5. T003 trades AZN (a usual instrument) but after the news: not suspicious.
        {"trader_id": "T003", "instrument": "AZN", "side": "SELL", "quantity": 850,
         "price": 10890.00, "time": TRADING_DAY.replace(hour=14, minute=20)},
        # 6. (Stage 4) T001's SECOND large Vodafone buy of the day. In one run,
        #    your decision on T001's first alert becomes a past case when this
        #    one is reviewed: the feedback loop, within a single day.
        {"trader_id": "T001", "instrument": "VOD", "side": "BUY", "quantity": 11000,
         "price": 72.40, "time": TRADING_DAY.replace(hour=15, minute=5)},
    ]
    trades.extend(planted)
    trades.sort(key=lambda t: t["time"])

    for number, trade in enumerate(trades, start=1):
        trade["trade_id"] = f"TR{number:04d}"
    return trades


def write_csv(path, rows, fields):
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def main():
    trades = build_trades()
    for t in trades:
        t["time"] = t["time"].isoformat()
    write_csv(DATA_DIR / "trades.csv", trades,
              ["trade_id", "time", "trader_id", "instrument", "side", "quantity", "price"])

    baselines = [
        {"trader_id": tid, "avg_quantity": p["avg_quantity"],
         "usual_instruments": ";".join(p["usual_instruments"])}
        for tid, p in TRADERS.items()
    ]
    write_csv(DATA_DIR / "baselines.csv", baselines,
              ["trader_id", "avg_quantity", "usual_instruments"])

    announcements = [
        {"instrument": a["instrument"], "time": a["time"].isoformat(), "headline": a["headline"]}
        for a in ANNOUNCEMENTS
    ]
    write_csv(DATA_DIR / "announcements.csv", announcements,
              ["instrument", "time", "headline"])

    write_csv(DATA_DIR / "past_cases.csv", PAST_CASES,
              ["case_id", "trader_id", "instrument", "date", "rule", "outcome", "analyst_note"])

    print(f"Wrote {len(trades)} trades, {len(baselines)} baselines, "
          f"{len(announcements)} announcements and {len(PAST_CASES)} past cases to {DATA_DIR}")


if __name__ == "__main__":
    main()
