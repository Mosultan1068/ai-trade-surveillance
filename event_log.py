"""
A simple system event log in DynamoDB: one line per thing that happens.

    log_event("rules", "FILE_PROCESSED", "trades_1000_1030.csv: 16 trades, 1 alert")
    log_event("dispatch", "REPORT_SAVED", "AL-TR0046: score 72, ...", alert_id="AL-TR0046")

Table: mini-surveillance-events
    partition key  log_date   e.g. 2026-12-13       -> all of a day's events together
    sort key       sort_key   <timestamp>#<random>  -> in time order, never clashing

Logging must never break the pipeline: if the write fails, we print a
warning and carry on.
"""

import os
import uuid
from datetime import datetime, timezone

import boto3

EVENTS_TABLE = os.environ.get("EVENTS_TABLE", "mini-surveillance-events")
_table = None


def log_event(component, event, message, alert_id=""):
    global _table
    now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    try:
        if _table is None:
            _table = boto3.resource("dynamodb").Table(EVENTS_TABLE)
        _table.put_item(Item={
            "log_date": now[:10],
            "sort_key": f"{now}#{uuid.uuid4().hex[:6]}",
            "logged_at": now,
            "component": component,
            "event": event,
            "alert_id": alert_id,
            "message": message,
        })
    except Exception as exc:   # never let logging stop a surveillance alert
        print(f"WARNING: event log write failed ({exc}): {component} {event} {message}")
