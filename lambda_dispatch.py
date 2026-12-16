"""
Stage 5, step 4: the DISPATCHER Lambda.

Woken up by SQS, one alert at a time. It sends the alert to the agents in
AgentCore (the same call as 'call_agent.py --cloud'), then saves the agents'
report to  s3://<feed bucket>/reports/<alert id>.json

    SQS message --> this function --> AgentCore agents --> report in S3

If anything fails, the function raises an error. SQS then makes the message
visible again later and Lambda retries it: nothing is lost.

Settings (Lambda environment variables):
    AGENT_ARN      the AgentCore runtime to call
    REPORT_BUCKET  where to save reports (the feed bucket, under reports/)
"""

import json
import os
import time
import uuid
from datetime import datetime, timezone

import boto3

from event_log import log_event  # one-line system log in DynamoDB

agentcore = boto3.client("bedrock-agentcore")
s3 = boto3.client("s3")
AGENT_ARN = os.environ["AGENT_ARN"]
REPORT_BUCKET = os.environ["REPORT_BUCKET"]


def handler(event, context):
    for record in event["Records"]:                  # batch size is 1: one alert
        message = json.loads(record["body"])          # {"alert": {...}}
        alert = message["alert"]
        try:
            _dispatch(message, alert)
        except Exception as exc:
            log_event("dispatch", "ERROR", f"{alert['alert_id']}: {type(exc).__name__}: {exc}",
                      alert_id=alert["alert_id"])
            raise          # SQS will retry the alert later


def _dispatch(message, alert):
    """Send one alert to the agents and save the report."""
    started = time.time()
    session_id = str(uuid.uuid4())                # a fresh, isolated agent session

    response = agentcore.invoke_agent_runtime(
        agentRuntimeArn=AGENT_ARN,
        runtimeSessionId=session_id,
        contentType="application/json",
        accept="application/json",
        payload=json.dumps(message).encode(),
    )
    result = json.loads(response["response"].read())
    try:   # close the session now instead of leaving it idle for 5 minutes
        agentcore.stop_runtime_session(agentRuntimeArn=AGENT_ARN, runtimeSessionId=session_id)
    except Exception:
        pass

    if "error" in result:
        raise RuntimeError(f"Agents returned an error for {alert['alert_id']}: {result['error']}")

    # Keep the alert itself (trader, stock, rules, source file) with the report,
    # so the front end has the whole case in one file.
    result["alert"] = alert
    result["seconds"] = round(time.time() - started, 1)
    result["processed_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # Saved under reports/, NOT incoming/, so this file can't trigger the rules again.
    key = f"reports/{alert['alert_id']}.json"
    s3.put_object(Bucket=REPORT_BUCKET, Key=key,
                  Body=json.dumps(result, indent=2).encode(),
                  ContentType="application/json")
    risk = result.get("risk") or {}
    line = (f"{alert['alert_id']}: score {risk.get('score')}, {result.get('outcome')}, "
            f"{time.time() - started:.1f}s -> s3://{REPORT_BUCKET}/{key}")
    print(line)
    log_event("dispatch", "REPORT_SAVED", line, alert_id=alert["alert_id"])
