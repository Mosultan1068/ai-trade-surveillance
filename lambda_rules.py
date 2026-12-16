"""
Stage 5, step 4: the RULES Lambda.

Woken up by S3 whenever a trade file lands in  s3://<feed bucket>/incoming/
It runs the SAME rules.py as stage 1 on every trade in the file, and puts one
message on the SQS queue for each alert. It never calls the AI: it's the
fast, cheap first filter (milliseconds per file).

    trade file lands in S3 --> this function --> one SQS message per alert
                                             --> processed/<file>.results.csv
                                                 (EVERY trade: alerted yes/no, and why)

The results file is the proof that every trade was checked, not only the
flagged ones, and it feeds the front end's "Trades" page.

Settings (Lambda environment variables):
    QUEUE_URL    the SQS queue to send alerts to
"""

import csv
import io
import json
import os
from urllib.parse import unquote_plus

import boto3

from event_log import log_event  # one-line system log in DynamoDB
from rules import check_trade   # stage 1's rules, unchanged

s3 = boto3.client("s3")
sqs = boto3.client("sqs")
QUEUE_URL = os.environ["QUEUE_URL"]


def handler(event, context):
    """Lambda calls this. 'event' is S3's message: which bucket, which file."""
    total_trades = total_alerts = 0

    for record in event["Records"]:                 # usually one file per event
        bucket = record["s3"]["bucket"]["name"]
        key = unquote_plus(record["s3"]["object"]["key"])   # S3 encodes spaces etc.
        body = s3.get_object(Bucket=bucket, Key=key)["Body"].read().decode("utf-8")

        file_name = key.split("/")[-1]
        alerts, results, trades_in_file = [], [], 0
        for trade in csv.DictReader(io.StringIO(body)):
            trade["quantity"] = int(trade["quantity"])
            trade["price"] = float(trade["price"])
            trades_in_file += 1
            hits = check_trade(trade)
            alert_id = f"AL-{trade['trade_id']}" if hits else ""
            results.append({**trade, "alerted": "yes" if hits else "no", "alert_id": alert_id,
                            "rules": "; ".join(h["rule"] for h in hits),
                            "why": " | ".join(h["detail"] for h in hits)})
            if hits:
                # The alert id comes from the trade id, so the SAME trade always
                # gets the SAME alert id, even if the file is uploaded twice.
                # (S3 events can arrive more than once: "at-least-once" delivery.)
                alerts.append({"alert_id": alert_id, "source_file": file_name,
                               "trade": trade, "rules": hits})
        total_trades += trades_in_file

        # Every trade's result, alerted or not, saved next to the reports.
        out = io.StringIO()
        writer = csv.DictWriter(out, fieldnames=list(results[0].keys()) if results else ["trade_id"])
        writer.writeheader()
        writer.writerows(results)
        s3.put_object(Bucket=bucket, Key=f"processed/{file_name}.results.csv",
                      Body=out.getvalue().encode(), ContentType="text/csv")

        # SQS takes up to 10 messages per call.
        for start in range(0, len(alerts), 10):
            chunk = alerts[start:start + 10]
            sqs.send_message_batch(QueueUrl=QUEUE_URL, Entries=[
                {"Id": str(i), "MessageBody": json.dumps({"alert": a})}
                for i, a in enumerate(chunk)
            ])
        total_alerts += len(alerts)
        summary = (f"{key}: {trades_in_file} trades checked, {len(alerts)} alerts queued: "
                   + ", ".join(a["alert_id"] for a in alerts))
        print(summary)
        log_event("rules", "FILE_PROCESSED", summary)
        for a in alerts:
            log_event("rules", "ALERT_QUEUED",
                      f"{a['alert_id']}: {a['trade']['trader_id']} {a['trade']['side']} "
                      f"{a['trade']['quantity']:,} {a['trade']['instrument']} "
                      f"({', '.join(h['rule'] for h in a['rules'])})",
                      alert_id=a["alert_id"])

    return {"trades": total_trades, "alerts": total_alerts}
