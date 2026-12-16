"""
Stage 3: run alerts through the LangGraph orchestrator and three agents.

    python stage3.py            3 contrasting alerts (cheap)
    python stage3.py --all      every alert
    python stage3.py --diagram  print the graph as a Mermaid diagram

Watch the PATH line for each alert: different alerts take different
routes through the graph. That's orchestration.
"""

import sys
import textwrap

from graph import build_graph
from stage2 import SAMPLE_TRADES, collect_alerts


def show(alert, result):
    t = alert["trade"]
    print("=" * 72)
    print(f"{alert['alert_id']}: {t['trader_id']} {t['side']} {t['quantity']:,} {t['instrument']}"
          f"  ({', '.join(h['rule'] for h in alert['rules'])})")
    print("-" * 72)
    print("PATH:  " + "  ->  ".join(step.split(":")[0] for step in result["trace"]))
    for step in result["trace"]:
        print(f"   - {step}")

    print("\nFACTS")
    for f in result.get("facts", []):
        print(textwrap.fill(f"{f['id']} [{f['source']}] {f['statement']}",
                            width=72, initial_indent="   ", subsequent_indent="      "))
    if result.get("unknowns"):
        print("   Unknown: " + "; ".join(result["unknowns"]))

    risk = result.get("risk", {})
    print(f"\nRISK: {risk.get('score')} / 100  ({risk.get('level')})")
    for r in risk.get("reasons", []):
        print(textwrap.fill(f"- {r['reason']}  [{', '.join(r.get('fact_ids', []))}]",
                            width=72, initial_indent="   ", subsequent_indent="     "))

    if result.get("report"):
        print("\nREPORT FOR HUMAN REVIEW")
        for line in result["report"].splitlines():
            print(textwrap.fill(line, width=72, initial_indent="   ", subsequent_indent="   ") if line else "")

    if result.get("checks"):
        print("\nCODE CHECKS FLAGGED:")
        for c in result["checks"]:
            print(f"   ! {c}")
    print(f"\nOUTCOME: {result.get('outcome')}\n")


if __name__ == "__main__":
    app = build_graph()

    if "--diagram" in sys.argv:
        print(app.get_graph().draw_mermaid())
        sys.exit()

    alerts = collect_alerts()
    if "--all" not in sys.argv:
        alerts = [a for a in alerts if a["trade"]["trade_id"] in SAMPLE_TRADES]

    for alert in alerts:
        result = app.invoke({"alert": alert, "trace": [], "checks": []})
        show(alert, result)
