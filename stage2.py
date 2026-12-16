"""
Stage 2: run the feed and rules, then let the context agent investigate alerts.

    python stage2.py          investigates 3 contrasting alerts (cheap)
    python stage2.py --all    investigates every alert

Watch which tools the agent chooses, and in what order. Nobody told it
the order: it decided for itself. That's what makes it an agent.
"""

import sys

from context_agent import run_context_agent
from feed import trade_feed
from rules import check_trade

# Alerts that look alike to the rules but differ in context:
#   T001's huge Vodafone order, T004's Lloyds buy (a regular Lloyds trader),
#   T005's AstraZeneca buy (a stock it never trades), and (from stage 4)
#   T001's second large Vodafone buy later the same day.
SAMPLE_TRADES = {"TR0046", "TR0067", "TR0110", "TR0165"}


def collect_alerts():
    alerts = []
    for trade in trade_feed():
        hits = check_trade(trade)
        if hits:
            alerts.append({"alert_id": f"AL{len(alerts) + 1:03d}", "trade": trade, "rules": hits})
    return alerts


if __name__ == "__main__":
    alerts = collect_alerts()
    if "--all" not in sys.argv:
        alerts = [a for a in alerts if a["trade"]["trade_id"] in SAMPLE_TRADES]

    for alert in alerts:
        t = alert["trade"]
        print("=" * 72)
        print(f"{alert['alert_id']}: {t['trader_id']} {t['side']} {t['quantity']:,} "
              f"{t['instrument']}  ({', '.join(h['rule'] for h in alert['rules'])})")
        print("-" * 72)
        result = run_context_agent(alert)
        print("\n   CONTEXT SUMMARY")
        for line in result["summary"].splitlines():
            print(f"   {line}")
        print(f"\n   ({len(result['steps'])} tool calls)\n")
