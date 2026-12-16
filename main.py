"""
Stage 1: run the feed, the rules and the queue.

    python make_data.py   (once, to create the data)
    python main.py

Flow:  feed -> rules -> queue -> (stage 1: print the alerts)

In stage 3 the bottom half of this file is replaced by the
orchestrator and its agents, which take alerts off the same queue.
"""

import queue

from feed import trade_feed
from rules import check_trade

alert_queue = queue.Queue()


def detect():
    """Producer: read every trade, run the rules, queue the ones that break a rule."""
    checked = 0
    for trade in trade_feed(delay_seconds=0):  # try 0.02 to watch it stream
        checked += 1
        hits = check_trade(trade)
        if hits:
            alert = {"alert_id": f"AL{alert_queue.qsize() + 1:03d}", "trade": trade, "rules": hits}
            alert_queue.put(alert)
            print(f"  ! {trade['trade_id']} {trade['trader_id']} {trade['instrument']} "
                  f"-> alert {alert['alert_id']}")
    return checked


def review_alerts():
    """Consumer: take each alert off the queue. In stage 3, the agents go here."""
    while not alert_queue.empty():
        alert = alert_queue.get()
        t = alert["trade"]
        print(f"\n{alert['alert_id']}  {t['time']}  {t['trader_id']}  "
              f"{t['side']} {t['quantity']:,} {t['instrument']} @ {t['price']}")
        for hit in alert["rules"]:
            print(f"    [{hit['rule']}] {hit['detail']}")
        alert_queue.task_done()


if __name__ == "__main__":
    print("Replaying the trade feed...")
    total = detect()
    count = alert_queue.qsize()
    print(f"\nChecked {total} trades, raised {count} alerts "
          f"({count / total:.1%} of trades go on for review).")
    print("\n--- Alerts waiting in the queue ---")
    review_alerts()
