"""
Stage 4: memory and the human.

    python stage4.py            run 4 sample alerts; you review each high-risk case
    python stage4.py --all      every alert
    python stage4.py --later    run alerts but DON'T review yet: cases wait, saved
    python stage4.py --review   review the cases left waiting by --later
    python stage4.py --memory   show the audit log and what the agents remember
    python stage4.py --reset    forget all decisions and waiting cases

Don't redirect this one to a file (no "> output.txt"): it asks you questions.

To see the feedback loop, in ONE run:
    1. python stage4.py --reset
    2. python stage4.py
       - AL001 (T001's first Vodafone buy): close it, giving a real reason
       - AL012 (T001's second Vodafone buy, later that day): look at its facts.
         Your decision on AL001 is now one of T001's past cases.
"""

import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

import memory
from graph import build_graph
from stage2 import SAMPLE_TRADES, collect_alerts
from stage3 import show

CHECKPOINT_DB = Path(__file__).parent / "data" / "checkpoints.db"


def ask_reviewer(payload):
    """The human side of the trust boundary: a person reads the report and decides."""
    print("\n" + "#" * 72)
    print(f"HUMAN REVIEW NEEDED: {payload['alert_id']}  (risk score {payload['risk_score']})")
    print("#" * 72)
    print(payload["report"])
    print("-" * 72)
    while True:
        choice = input("Your decision: [e]scalate or [c]lose? ").strip().lower()
        if choice in ("e", "c"):
            break
        print("Please type e or c.")
    # A reason goes into the audit trail and becomes evidence for future cases,
    # so "1" or "yy" won't do: ask until it actually explains something.
    while True:
        note = input("Reason (one line, saved to memory): ").strip()
        if len(note) >= 10 and len(note.split()) >= 2:
            break
        print("Please give a real reason (at least a few words): it goes into the audit trail.")
    return {"decision": "escalated" if choice == "e" else "closed", "note": note}


def waiting_cases(app, saver):
    """Find cases paused at human review, by reading the checkpoint database."""
    # list() first, then look each case up. The checkpointer holds a lock while
    # it lists, so reading a case DURING the listing would wait for itself forever.
    thread_ids = [c.config["configurable"]["thread_id"] for c in saver.list(None)]
    seen, waiting = set(), []
    for thread_id in thread_ids:
        if thread_id in seen:
            continue
        seen.add(thread_id)
        config = {"configurable": {"thread_id": thread_id}}
        if "human_review" in app.get_state(config).next:
            waiting.append(config)
    return waiting


def resume(app, config):
    """Pick up a paused case exactly where it stopped, with the reviewer's answer."""
    state = app.get_state(config)
    payload = state.tasks[0].interrupts[0].value
    answer = ask_reviewer(payload)
    return app.invoke(Command(resume=answer), config)


def main():
    if "--memory" in sys.argv:
        rows = memory.audit_log()
        print(f"AUDIT LOG: every decision ever made ({len(rows)}), never changed\n")
        for r in rows:
            print(f"  D-{r['id']:04d}  {r['decided_at']}  {r['alert_id']} {r['trade_id']} "
                  f"{r['trader_id']} {r['instrument']}  score {r['risk_score']}  "
                  f"{r['decision']} by {r['decided_by']}"
                  + (f"  -- \"{r['note']}\"" if r["note"] else ""))
        print("\nWHAT THE AGENTS SEE: latest HUMAN decision per trade, by trader\n")
        for trader in sorted({r["trader_id"] for r in rows}):
            for c in memory.decisions_for_trader(trader):
                print(f"  {trader}  {c['case_id']}  {c['trade_id']}  {c['outcome']}"
                      f"  -- \"{c['analyst_note']}\"")
        print("\n(The trade under review is also left out of its own history.)")
        return

    if "--reset" in sys.argv:
        memory.reset()
        CHECKPOINT_DB.unlink(missing_ok=True)
        print("Memory and waiting cases cleared.")
        return

    CHECKPOINT_DB.parent.mkdir(exist_ok=True)
    with sqlite3.connect(CHECKPOINT_DB, check_same_thread=False) as conn:
        saver = SqliteSaver(conn)
        app = build_graph(with_review=True, checkpointer=saver)

        if "--review" in sys.argv:
            cases = waiting_cases(app, saver)
            print(f"{len(cases)} case(s) waiting for review.")
            for config in cases:
                result = resume(app, config)
                print(f"   -> {result['outcome']}, saved as {result['case_id']}")
            return

        alerts = collect_alerts()
        if "--all" not in sys.argv:
            alerts = [a for a in alerts if a["trade"]["trade_id"] in SAMPLE_TRADES]
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S")

        for alert in alerts:
            # Each run of an alert gets its own thread: the checkpointer's key for its state.
            config = {"configurable": {"thread_id": f"{alert['alert_id']}-{stamp}"}}
            result = app.invoke({"alert": alert, "trace": [], "checks": []}, config)

            if "__interrupt__" in result:  # the graph paused at human review
                if "--later" in sys.argv:
                    print(f"{alert['alert_id']}: waiting for human review (saved). "
                          "Run with --review to decide.")
                    continue
                result = resume(app, config)

            show(alert, result)
            print(f"SAVED TO MEMORY AS: {result['case_id']}\n")


if __name__ == "__main__":
    main()
