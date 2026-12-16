"""
Stage 2: the tools the context agent can use.

A tool is just a normal Python function. What makes it a "tool" is
the description we give the model (TOOL_SPECS below): the model reads
the descriptions, decides which tool to call and with what inputs, and
our code runs the function and hands back the result.

The model never touches the data directly. It can only ask, through
these three doors. That is an important safety property.
"""

import csv
from datetime import datetime
from pathlib import Path

DATA_DIR = Path(__file__).parent / "data"


def _read(name):
    with open(DATA_DIR / name, newline="") as f:
        return list(csv.DictReader(f))


# ---------- the three tools ----------

def get_trader_baseline(trader_id):
    """The trader's normal behaviour: average trade size and usual instruments."""
    for row in _read("baselines.csv"):
        if row["trader_id"] == trader_id:
            return {
                "trader_id": trader_id,
                "average_quantity": int(row["avg_quantity"]),
                "usual_instruments": row["usual_instruments"].split(";"),
            }
    return {"error": f"No baseline found for trader {trader_id}"}


def get_past_cases(trader_id, exclude_trade_id="", before_time=None):
    """
    Earlier alerts on this trader and how they were closed.

    Stage 4: this now reads TWO sources:
      - past_cases.csv: the historic cases we started with
      - memory.db: decisions made by YOU in the human review step
    That second source is the feedback loop: your decision on one alert
    becomes a past case the agents see when this trader is flagged again.

    exclude_trade_id and before_time are NOT shown to the model (they aren't
    in TOOL_SPECS). The code fills them in, so the trade under review is never
    its own history, and decisions on LATER trades never count as "prior"
    cases (FIX D), whatever the model asks for.
    """
    import memory  # imported here so stage 2 still runs without stage 4's files

    cases = [c for c in _read("past_cases.csv") if c["trader_id"] == trader_id]
    cases += memory.decisions_for_trader(trader_id, exclude_trade_id, before_time)
    return {"trader_id": trader_id, "case_count": len(cases), "cases": cases}


def get_trader_activity(trader_id, instrument, before_time):
    """
    The trader's trading in one instrument earlier the same day, up to
    (not including) before_time. Only looks backwards, so the agent can't
    peek at trades that hadn't happened yet when the alert was raised.
    """
    cutoff = datetime.fromisoformat(before_time)
    rows = [
        r for r in _read("trades.csv")
        if r["trader_id"] == trader_id
        and r["instrument"] == instrument
        and datetime.fromisoformat(r["time"]) < cutoff
    ]
    buys = [r for r in rows if r["side"] == "BUY"]
    sells = [r for r in rows if r["side"] == "SELL"]
    return {
        "trader_id": trader_id,
        "instrument": instrument,
        "trades_earlier_today": len(rows),
        "buys": len(buys),
        "sells": len(sells),
        "buy_quantity": sum(int(r["quantity"]) for r in buys),
        "sell_quantity": sum(int(r["quantity"]) for r in sells),
        "first_trade_time": rows[0]["time"] if rows else None,
    }


# ---------- what the model sees: names, descriptions, input formats ----------
# The descriptions matter a lot. The model chooses tools by reading them.

TOOL_SPECS = [
    {"toolSpec": {
        "name": "get_trader_baseline",
        "description": "Get a trader's normal behaviour: their average trade size "
                       "and the instruments they usually trade.",
        "inputSchema": {"json": {
            "type": "object",
            "properties": {"trader_id": {"type": "string", "description": "e.g. T001"}},
            "required": ["trader_id"],
        }},
    }},
    {"toolSpec": {
        "name": "get_past_cases",
        "description": "Get earlier surveillance alerts on a trader and how analysts "
                       "closed them (false positive, escalated, and so on).",
        "inputSchema": {"json": {
            "type": "object",
            "properties": {"trader_id": {"type": "string"}},
            "required": ["trader_id"],
        }},
    }},
    {"toolSpec": {
        "name": "get_trader_activity",
        "description": "Get a summary of a trader's trades in one instrument earlier "
                       "the same day, before a given time. Use it to see whether the "
                       "flagged trade fits a pattern of regular trading.",
        "inputSchema": {"json": {
            "type": "object",
            "properties": {
                "trader_id": {"type": "string"},
                "instrument": {"type": "string", "description": "e.g. LLOY"},
                "before_time": {"type": "string",
                                "description": "ISO time of the flagged trade, e.g. 2026-09-14T10:50:00"},
            },
            "required": ["trader_id", "instrument", "before_time"],
        }},
    }},
]

TOOLS = {
    "get_trader_baseline": get_trader_baseline,
    "get_past_cases": get_past_cases,
    "get_trader_activity": get_trader_activity,
}


def run_tool(name, tool_input, alert_time=None, current_trade_id=None):
    """
    Run the tool the model asked for. Errors go back to the model as data, not crashes.

    Stage 4, the look-ahead fix: the model chooses the tool's inputs, so the
    code must check them. If the model asks get_trader_activity for a time
    AFTER the flagged trade, it could see trades that hadn't happened yet
    when the alert was raised. In stage 3 the agent happened to behave; here
    the code makes sure, whatever the model asks for. The rule lives in the
    code, not the prompt: tools never rely on the model behaving well.
    """
    if name not in TOOLS:
        return {"error": f"Unknown tool {name}"}

    note = None
    if name == "get_trader_activity" and alert_time and "before_time" in tool_input:
        try:
            asked = datetime.fromisoformat(tool_input["before_time"])
            limit = datetime.fromisoformat(alert_time)
            if asked > limit:
                tool_input = {**tool_input, "before_time": alert_time}
                note = (f"before_time {asked.isoformat()} is after the flagged trade, so it was "
                        f"limited to {alert_time}. Trades after the alert are not available.")
        except ValueError:
            pass  # a badly formed time is reported by the tool itself below

    # Stage 4, FIX B: the code (not the model) tells get_past_cases which
    # trade is under review, so that trade is left out of its own history.
    if name == "get_past_cases" and current_trade_id:
        tool_input = {**tool_input, "exclude_trade_id": current_trade_id}
    # FIX D: and only decisions on trades made before this one count as history.
    if name == "get_past_cases" and alert_time:
        tool_input = {**tool_input, "before_time": alert_time}

    try:
        result = TOOLS[name](**tool_input)
    except Exception as exc:  # bad input from the model: tell it, let it try again
        return {"error": f"{type(exc).__name__}: {exc}"}
    if note:
        result["note"] = note  # tell the model what happened, so it doesn't misread the result
    return result
