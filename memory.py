"""
Stage 4: long-term memory, as plain SQL.

Two kinds of memory exist in the system:

  Short-term  the state of ONE alert as it moves through the graph (facts,
              risk, report). LangGraph's checkpointer saves it, so a case can
              pause for human review and carry on later, even after a restart.

  Long-term   what the system has learned ACROSS alerts. That's this file.

Version 2 of this file fixes three flaws found in testing, where the same
trades were reviewed many times and the agents counted those repeat reviews
as a "history" against the trader:

  FIX A  Audit log vs working memory. Every decision is APPENDED to an
         audit log and never changed: regulators expect the full history.
         The agents see a different view: only the LATEST decision per trade.

  FIX B  A trade is never its own history. The trade under review is left
         out of its own past cases.

  FIX C  Only human-verified decisions become evidence. Automatic closures
         are logged for audit, but not shown to the agents as past cases.
         Otherwise the system feeds on its own output: it closes an alert,
         then sees "a history of false positives" and closes the next one
         more readily, and so on. An echo, not learning.

  FIX D  No looking into the future. A decision only counts as history if
         its trade happened BEFORE the trade under review. Without this,
         T001's 10:12 trade was judged using a decision about its 15:05 trade,
         presented as a "prior escalation". The same look-ahead problem we
         fixed in the tools, showing up in the memory instead.

LangGraph also offers a "Store" for long-term memory. We use plain SQLite
on purpose: you can open it, query it, and see exactly what the agents will
remember.

STAGE 5, STEP 3: the same memory, in DynamoDB.
  If the environment variable MEMORY_TABLE is set, every function below uses
  that DynamoDB table instead of SQLite. Same functions, same fixes, same
  answers; only the storage changes. Nothing else in the project has to know.

  Key design (list the question first, then design the key):
    question   "human decisions on trader T, on trades BEFORE time X"
    partition  trader_id                               -> WHERE trader_id = :t
    sort key   trade_time # trade_id # decided_at      -> rows kept in time order
  So "sort_key < X" is FIX D, done by the database. FIX A (latest per trade),
  FIX B (not itself) and FIX C (humans only) run in Python, because DynamoDB
  has no GROUP BY or subqueries.
"""

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

# Set to a table name to use DynamoDB (the cloud agents do this); unset = SQLite.
MEMORY_TABLE = os.environ.get("MEMORY_TABLE", "")

# Stage 5: the location can be changed with MEMORY_DB. In AgentCore the code's
# own folder is read-only, so the cloud version points this at /tmp (a scratch
# area that's wiped when the session ends). That's fine for step 2, and it's
# exactly why step 3 moves memory to DynamoDB, which lasts.
DB_PATH = Path(os.environ.get("MEMORY_DB", Path(__file__).parent / "data" / "memory.db"))

# FIX A: an append-only audit log. Each review gets its own row (id), so the
# same trade can appear many times, and nothing is ever overwritten.
SCHEMA = """
CREATE TABLE IF NOT EXISTS decision_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,   -- order of decisions
    alert_id     TEXT NOT NULL,
    trade_id     TEXT NOT NULL,
    trade_time   TEXT,               -- when the TRADE happened (FIX D)
    trader_id    TEXT NOT NULL,
    instrument   TEXT NOT NULL,
    rules        TEXT NOT NULL,      -- the rules the trade broke
    risk_score   INTEGER,
    decision     TEXT NOT NULL,      -- 'escalated', 'closed' or 'auto-closed'
    decided_by   TEXT NOT NULL,      -- 'human' or 'system'
    note         TEXT,               -- the reviewer's reason
    decided_at   TEXT NOT NULL       -- ISO timestamp
)
"""

# What the agents see: for each trade, only its LATEST HUMAN decision,
# excluding the trade being reviewed now. The subquery picks the newest
# human row per trade_id ("latest row per key", a classic SQL pattern).
WORKING_MEMORY_SQL = """
SELECT d.*
FROM   decision_log d
WHERE  d.trader_id  = :trader_id
  AND  d.decided_by = 'human'                      -- FIX C: human decisions only
  AND  d.trade_id  != :exclude_trade_id            -- FIX B: not its own history
  AND  (:before_time IS NULL                       -- FIX D: only trades that happened
        OR d.trade_time < :before_time)            --        before the one under review
  AND  d.id = (SELECT MAX(d2.id)                   -- FIX A: latest decision per trade
               FROM   decision_log d2
               WHERE  d2.trade_id   = d.trade_id
                 AND  d2.decided_by = 'human')
ORDER  BY d.decided_at
"""


def _connect():
    DB_PATH.parent.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute(SCHEMA)
    # Schema migration: a memory.db made before FIX D has no trade_time column.
    # Add it rather than lose the audit log. Old rows get NULL, and NULL never
    # passes "trade_time < x", so they stay in the audit log but drop out of
    # the agents' view (we can't prove when their trades happened).
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(decision_log)")}
    if "trade_time" not in columns:
        conn.execute("ALTER TABLE decision_log ADD COLUMN trade_time TEXT")
    return conn


def save_decision(alert, risk_score, decision, decided_by, note=""):
    """Append one decision to the audit log. Returns its case reference."""
    if MEMORY_TABLE:
        return _dynamo_save(alert, risk_score, decision, decided_by, note)
    t = alert["trade"]
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO decision_log (alert_id, trade_id, trade_time, trader_id, instrument, rules, "
            "risk_score, decision, decided_by, note, decided_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (alert["alert_id"], t["trade_id"], t["time"], t["trader_id"], t["instrument"],
             ", ".join(h["rule"] for h in alert["rules"]), risk_score, decision,
             decided_by, note, datetime.now().replace(microsecond=0).isoformat()),
        )
        return f"D-{cur.lastrowid:04d} ({t['trade_id']})"


def decisions_for_trader(trader_id, exclude_trade_id="", before_time=None):
    """
    The agents' view of past decisions on a trader, shaped like rows in past_cases.csv.
    before_time: only decisions on trades that happened before this time (FIX D).
    Left as None (as --memory does), no time limit applies.
    """
    if MEMORY_TABLE:
        return _dynamo_decisions_for_trader(trader_id, exclude_trade_id, before_time)
    with _connect() as conn:
        rows = conn.execute(WORKING_MEMORY_SQL, {"trader_id": trader_id,
                                                 "exclude_trade_id": exclude_trade_id,
                                                 "before_time": before_time}).fetchall()
    return [{
        "case_id": f"D-{r['id']:04d}",
        "trader_id": r["trader_id"],
        "instrument": r["instrument"],
        "date": r["decided_at"][:10],
        "rule": r["rules"],
        "outcome": ("Escalated by human reviewer" if r["decision"] == "escalated"
                    else "Closed by human reviewer - false positive"),
        "analyst_note": r["note"] or "",
        "trade_id": r["trade_id"],
        "trade_time": r["trade_time"],
    } for r in rows]


def audit_log():
    """Every decision ever made, in order: the full history, for auditors."""
    if MEMORY_TABLE:
        return _dynamo_audit_log()
    with _connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM decision_log ORDER BY id")]


def reset():
    """Forget everything (for testing). Also removes the old version-1 table."""
    if MEMORY_TABLE:
        return _dynamo_reset()
    with _connect() as conn:
        conn.execute("DROP TABLE IF EXISTS decision_log")
        conn.execute("DROP TABLE IF EXISTS decisions")   # left over from version 1


# ---------------------------------------------------------------------------
# DynamoDB versions (stage 5, step 3). Used only when MEMORY_TABLE is set.
# ---------------------------------------------------------------------------

def _table():
    import boto3
    from config import AWS_REGION
    return boto3.resource("dynamodb", region_name=AWS_REGION).Table(MEMORY_TABLE)


def _dynamo_save(alert, risk_score, decision, decided_by, note):
    t = alert["trade"]
    # Microseconds keep two quick reviews of the same trade from sharing a key
    # (an identical key would OVERWRITE, breaking the append-only audit log).
    decided_at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    _table().put_item(Item={
        "trader_id": t["trader_id"],                                     # partition key
        "sort_key": f"{t['time']}#{t['trade_id']}#{decided_at}",         # sort key
        "alert_id": alert["alert_id"],
        "trade_id": t["trade_id"],
        "trade_time": t["time"],
        "instrument": t["instrument"],
        "rules": ", ".join(h["rule"] for h in alert["rules"]),
        "risk_score": int(risk_score) if risk_score is not None else None,
        "decision": decision,
        "decided_by": decided_by,
        "note": note or "",
        "decided_at": decided_at,
    })
    # No AUTOINCREMENT in DynamoDB, so the reference is built from the time.
    return f"D-{decided_at[:23].replace('-', '').replace(':', '')} ({t['trade_id']})"


def _query_all(**kwargs):
    """A Query returns at most 1 MB per call; keep asking until it's all read."""
    table, items = _table(), []
    while True:
        page = table.query(**kwargs)
        items += page["Items"]
        if "LastEvaluatedKey" not in page:
            return items
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def _dynamo_decisions_for_trader(trader_id, exclude_trade_id, before_time):
    from boto3.dynamodb.conditions import Key
    condition = Key("trader_id").eq(trader_id)                    # one partition: fast
    if before_time:
        # FIX D, done by the database: every sort key starts with the trade's
        # time, so "less than the alert's time" means "traded earlier".
        condition &= Key("sort_key").lt(before_time)
    items = _query_all(KeyConditionExpression=condition)

    latest = {}                                                   # trade_id -> newest item
    for item in items:
        if item["decided_by"] != "human":                         # FIX C
            continue
        if item["trade_id"] == exclude_trade_id:                  # FIX B
            continue
        current = latest.get(item["trade_id"])
        if current is None or item["decided_at"] > current["decided_at"]:
            latest[item["trade_id"]] = item                       # FIX A
    rows = sorted(latest.values(), key=lambda i: i["decided_at"])
    return [{
        "case_id": f"D-{r['decided_at'][:23].replace('-', '').replace(':', '')}",
        "trader_id": r["trader_id"],
        "instrument": r["instrument"],
        "date": r["decided_at"][:10],
        "rule": r["rules"],
        "outcome": ("Escalated by human reviewer" if r["decision"] == "escalated"
                    else "Closed by human reviewer - false positive"),
        "analyst_note": r.get("note", ""),
        "trade_id": r["trade_id"],
        "trade_time": r["trade_time"],
    } for r in rows]


def _dynamo_audit_log():
    # A Scan reads the WHOLE table. Fine for a few dozen rows; at scale an
    # audit export would use DynamoDB's S3 export instead of scanning.
    table, items, kwargs = _table(), [], {}
    while True:
        page = table.scan(**kwargs)
        items += page["Items"]
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    items.sort(key=lambda i: i["decided_at"])
    for number, item in enumerate(items, start=1):
        item["id"] = number                          # stage4.py prints an id column
        if item.get("risk_score") is not None:
            item["risk_score"] = int(item["risk_score"])   # DynamoDB returns Decimal
    return items


def _dynamo_reset():
    table = _table()
    with table.batch_writer() as batch:
        for item in _dynamo_audit_log():
            batch.delete_item(Key={"trader_id": item["trader_id"], "sort_key": item["sort_key"]})
