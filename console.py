"""
The surveillance console: the front end for the whole pipeline.

    pip install streamlit
    streamlit run console.py

Runs on your laptop and talks to AWS with your 'aws login' identity.
It only READS what the pipeline produced, except in three places:
    Upload       puts a trade file in s3://<bucket>/incoming/  (starts the pipeline)
    Case review  saves a human decision to the DynamoDB memory (agents learn from it)
    Reset demo   clears the demo data (asks for confirmation first)

Where each page gets its data:
    Status strip   S3 + SQS + both DynamoDB tables
    Files          s3://<bucket>/processed/*.results.csv   (one per trade file)
    Trades         one results file: EVERY trade, alerted or not, and why
    Alerts         s3://<bucket>/reports/*.json  +  human decisions in DynamoDB
    Case review    one report + its timeline from the event log
    System log     DynamoDB table mini-surveillance-events
    Audit log      DynamoDB table mini-surveillance-decisions
"""

import csv
import io
import os
from datetime import datetime, timedelta, timezone

# Memory goes to DynamoDB (as in the cloud). Must be set BEFORE importing memory.
os.environ.setdefault("MEMORY_TABLE", "mini-surveillance-decisions")

import boto3
import pandas as pd
import streamlit as st
from boto3.dynamodb.conditions import Key
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError

import memory
from event_log import log_event
from rules import ANNOUNCEMENT_WINDOW, SIZE_MULTIPLE

ANNOUNCEMENT_WINDOW_HOURS = int(ANNOUNCEMENT_WINDOW.total_seconds() // 3600)

REGION = "eu-north-1"
ACCOUNT = "280655930331"
BUCKET = f"mini-surveillance-feed-{ACCOUNT}"
QUEUE_URL = f"https://sqs.{REGION}.amazonaws.com/{ACCOUNT}/mini-surveillance-alerts"
EVENTS_TABLE = "mini-surveillance-events"

st.set_page_config(page_title="Trade surveillance console", page_icon="🔎", layout="wide")


# ---------------------------------------------------------------------------
# Talking to AWS. Results are cached for 15 seconds so the pages stay fast;
# the Refresh button clears the cache.
# ---------------------------------------------------------------------------

@st.cache_resource
def aws(service):
    return boto3.client(service, region_name=REGION)


@st.cache_resource
def events_table():
    return boto3.resource("dynamodb", region_name=REGION).Table(EVENTS_TABLE)


def list_keys(prefix):
    """Every S3 object under a prefix, newest first."""
    items, kwargs = [], {"Bucket": BUCKET, "Prefix": prefix}
    while True:
        page = aws("s3").list_objects_v2(**kwargs)
        items += page.get("Contents", [])
        if not page.get("IsTruncated"):
            break
        kwargs["ContinuationToken"] = page["NextContinuationToken"]
    return sorted(items, key=lambda o: o["LastModified"], reverse=True)


def read_text(key):
    return aws("s3").get_object(Bucket=BUCKET, Key=key)["Body"].read().decode("utf-8")


@st.cache_data(ttl=15)
def load_files():
    """One row per processed trade file, from processed/<file>.results.csv."""
    rows = []
    for obj in list_keys("processed/"):
        if not obj["Key"].endswith(".results.csv"):
            continue
        trades = list(csv.DictReader(io.StringIO(read_text(obj["Key"]))))
        rows.append({
            "file": obj["Key"].split("/")[-1].removesuffix(".results.csv"),
            "processed (UTC)": obj["LastModified"].strftime("%Y-%m-%d %H:%M:%S"),
            "trades": len(trades),
            "alerts": sum(t["alerted"] == "yes" for t in trades),
            "results_key": obj["Key"],
        })
    return rows


@st.cache_data(ttl=15)
def load_trades(results_key):
    return pd.DataFrame(list(csv.DictReader(io.StringIO(read_text(results_key)))))


@st.cache_data(ttl=15)
def load_reports():
    """Every agent report, as saved by the dispatcher."""
    import json
    reports = []
    for obj in list_keys("reports/"):
        if obj["Key"].endswith(".json"):
            report = json.loads(read_text(obj["Key"]))
            report.setdefault("processed_at", obj["LastModified"].isoformat(timespec="seconds"))
            reports.append(report)
    return reports


@st.cache_data(ttl=15)
def load_audit_log():
    return memory.audit_log()


@st.cache_data(ttl=15)
def load_events(day):
    items, kwargs = [], {"KeyConditionExpression": Key("log_date").eq(day)}
    while True:
        page = events_table().query(**kwargs)
        items += page["Items"]
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return items


@st.cache_data(ttl=15)
def queue_depth():
    attrs = aws("sqs").get_queue_attributes(
        QueueUrl=QUEUE_URL,
        AttributeNames=["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"],
    )["Attributes"]
    return int(attrs["ApproximateNumberOfMessages"]), int(attrs["ApproximateNumberOfMessagesNotVisible"])


def alert_for(report):
    """The alert (trade + rules) behind a report.

    Reports made since the dispatcher update carry it under "alert". Older
    reports don't, so we rebuild it from the results files the rules Lambda
    wrote. Returns None if the trade can't be found anywhere.
    """
    if report.get("alert", {}).get("trade"):
        return report["alert"]
    trade_id = report.get("trade_id")
    if not trade_id:
        return None
    for f in load_files():
        trades = load_trades(f["results_key"])
        match = trades[trades["trade_id"] == trade_id]
        if not match.empty:
            row = match.iloc[0].to_dict()
            trade = {k: row[k] for k in ("trade_id", "time", "trader_id", "instrument", "side", "quantity", "price")}
            trade["quantity"], trade["price"] = int(trade["quantity"]), float(trade["price"])
            rules = [{"rule": r.strip(), "detail": d.strip()}
                     for r, d in zip(str(row.get("rules", "")).split(";"), str(row.get("why", "")).split("|"))
                     if r.strip()]
            return {"alert_id": report.get("alert_id") or f"AL-{trade_id}", "trade": trade,
                    "rules": rules, "source_file": f["file"]}
    return None


def latest_human_decisions():
    """trade_id -> the latest human decision on it (the 'latest one counts' rule)."""
    latest = {}
    for d in load_audit_log():
        if d["decided_by"] == "human":
            latest[d["trade_id"]] = d          # audit log is in time order
    return latest


def case_status(report, decisions):
    trade_id = report.get("alert", {}).get("trade", {}).get("trade_id") or report.get("trade_id")
    if trade_id in decisions:
        return "Escalated" if decisions[trade_id]["decision"] == "escalated" else "Closed by human"
    if str(report.get("outcome", "")).startswith("Closed"):
        return "Auto-closed"
    return "Awaiting review"


def alert_rows(reports, decisions):
    rows = []
    for r in reports:
        alert, risk = alert_for(r) or {}, r.get("risk") or {}
        trade = alert.get("trade", {})
        rows.append({
            "alert": r.get("alert_id") or alert.get("alert_id"),
            "status": case_status(r, decisions),
            "score": risk.get("score"),
            "level": risk.get("level"),
            "trader": trade.get("trader_id", ""),
            "trade": (f"{trade.get('side', '')} {int(trade.get('quantity', 0)):,} {trade.get('instrument', '')}"
                      if trade else "(details missing)"),
            "rules": ", ".join(h["rule"] for h in alert.get("rules", [])),
            "trade time": trade.get("time"),
            "file": alert.get("source_file", ""),
            "analysed (UTC)": str(r.get("processed_at", ""))[:19].replace("T", " "),
            "seconds": r.get("seconds"),
        })
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

def status_strip():
    today = datetime.now(timezone.utc).date().isoformat()
    events = load_events(today)
    reports, decisions = load_reports(), latest_human_decisions()
    statuses = [case_status(r, decisions) for r in reports]
    waiting, in_progress = queue_depth()
    errors = sum(e["event"] == "ERROR" for e in events)
    cols = st.columns(6)
    cols[0].metric("Files today", sum(e["event"] == "FILE_PROCESSED" for e in events))
    cols[1].metric("Alerts today", sum(e["event"] == "ALERT_QUEUED" for e in events))
    cols[2].metric("Awaiting review", statuses.count("Awaiting review"))
    cols[3].metric("In the queue", waiting, f"{in_progress} being analysed" if in_progress else None,
                   delta_color="off")
    cols[4].metric("Errors today", errors)
    cols[5].markdown("**System**  \n" + (":red[● check errors]" if errors else ":green[● healthy]"))


# Colours for the journey diagram: one colour per part of the system.
ZONE = {
    "teal":   {"fill": "#E1F5EE", "stroke": "#0F6E56", "title": "#085041", "sub": "#0F6E56"},   # automatic
    "purple": {"fill": "#EEEDFE", "stroke": "#534AB7", "title": "#3C3489", "sub": "#534AB7"},   # AI
    "amber":  {"fill": "#FAEEDA", "stroke": "#854F0B", "title": "#633806", "sub": "#854F0B"},   # human
    "gray":   {"fill": "#F1EFE8", "stroke": "#888780", "title": "#444441", "sub": "#5F5E5A"},   # technology
}


def journey_svg(live):
    """'The life of a trade': 7 plain-English steps, the technology in a grey tag
    beside each (with a live count), and the learning loop from step 7 to step 4."""
    steps = [  # (zone, title, subtitle, technology, live count)
        ("teal", "Trade file arrives", "An order system drops a CSV", "S3 inbox", live["files"]),
        ("teal", "Rules check every trade", "Most pass, unusual ones flagged", "Rules Lambda", live["trades"]),
        ("teal", "Alerts wait in line", "Two at a time, retried if they fail", "SQS queue", live["queue"]),
        ("purple", "AI agents investigate", "Gather facts, score risk, write report", "AgentCore + Bedrock", live["analysed"]),
        ("purple", "Report ready", "Low risk closed, high risk to a human", "S3 outbox", live["outcomes"]),
        ("amber", "Analyst reviews and decides", "Escalate or close, with a reason", "This console", live["human"]),
        ("amber", "Memory learns", "Later alerts see this decision", "DynamoDB memory", live["memory"]),
    ]
    zones = {0: "Automatic: detect", 3: "AI: investigate", 5: "Human: decide and learn"}
    out, y = [], 56
    font = "font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif"
    for i, (zone, title, sub, tech, count) in enumerate(steps):
        c, g = ZONE[zone], ZONE["gray"]
        if i in zones:
            if i:
                out.append(f'<line x1="275" y1="{y - 36}" x2="275" y2="{y - 4}" stroke="#888780" '
                           f'stroke-width="1.5" marker-end="url(#arrow)"/>')
            out.append(f'<text x="90" y="{y - 14}" font-size="14" font-weight="600" fill="#2C2C2A">{zones[i]}</text>')
        elif i:
            out.append(f'<line x1="275" y1="{y - 11}" x2="275" y2="{y - 3}" stroke="#888780" '
                       f'stroke-width="1.5" marker-end="url(#arrow)"/>')
        out.append(f'''
<circle cx="60" cy="{y + 25}" r="16" fill="{c['fill']}" stroke="{c['stroke']}" stroke-width="1"/>
<text x="60" y="{y + 30}" text-anchor="middle" font-size="14" font-weight="600" fill="{c['title']}">{i + 1}</text>
<rect x="90" y="{y}" width="370" height="50" rx="8" fill="{c['fill']}" stroke="{c['stroke']}" stroke-width="0.8"/>
<text x="106" y="{y + 21}" font-size="14" font-weight="600" fill="{c['title']}">{title}</text>
<text x="106" y="{y + 39}" font-size="12" fill="{c['sub']}">{sub}</text>
<rect x="480" y="{y}" width="170" height="50" rx="8" fill="{g['fill']}" stroke="{g['stroke']}" stroke-width="0.8"/>
<text x="565" y="{y + 21}" text-anchor="middle" font-size="12" font-weight="600" fill="{g['title']}">{tech}</text>
<text x="565" y="{y + 39}" text-anchor="middle" font-size="12" fill="#185FA5">{count}</text>''')
        y += 62 if (i + 1) not in zones else 94
    loop_from, loop_to = 56 + 62 * 4 + 94 * 2 + 25, 56 + 62 * 2 + 94 + 25   # centre of step 7 -> step 4
    return f'''<svg viewBox="0 0 680 626" width="680" height="626" role="img" style="{font}"
     font-family="Segoe UI, Helvetica, Arial, sans-serif" aria-label="The life of a trade in the surveillance system">
<defs><marker id="arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
<path d="M2 1L8 5L2 9" fill="none" stroke="#888780" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></marker></defs>
{"".join(out)}
<path d="M44 {loop_from} L24 {loop_from} L24 {loop_to} L40 {loop_to}" fill="none" stroke="#854F0B"
      stroke-width="1.5" stroke-dasharray="4 3" marker-end="url(#arrow)"/>
<rect x="90" y="566" width="560" height="40" rx="8" fill="#F1EFE8" stroke="#888780" stroke-width="0.8"/>
<text x="370" y="591" text-anchor="middle" font-size="12" fill="#444441">Every step is logged (event log) and timed (traces) \u00b7 {live["events"]}</text>
</svg>'''


def page_architecture():
    st.subheader("The life of a trade")
    st.caption("Each step in plain English, with the technology behind it and a live count. "
               "A trade file arriving is the only trigger.")
    files, reports, decisions = load_files(), load_reports(), latest_human_decisions()
    waiting, in_progress = queue_depth()
    statuses = [case_status(r, decisions) for r in reports]
    audit = load_audit_log()
    today = datetime.now(timezone.utc).date().isoformat()
    live = {
        "files": f"{len(files)} files received",
        "trades": f"{sum(f['trades'] for f in files)} trades checked",
        "queue": f"{waiting} waiting \u00b7 {in_progress} in progress",
        "analysed": f"{len(reports)} alerts analysed",
        "outcomes": f"{statuses.count('Auto-closed')} auto-closed \u00b7 {statuses.count('Awaiting review')} to review",
        "human": f"{sum(1 for d in audit if d['decided_by'] == 'human')} human decisions",
        "memory": f"{len(audit)} decisions stored",
        "events": f"{len(load_events(today))} events logged today",
    }
    # Shown as an image: Streamlit displays SVG drawings as pictures without
    # altering them (st.html would strip the drawing out for safety).
    st.image(journey_svg(live), width=780)
    st.markdown(
        f"- **Rules:** LARGE_SIZE (over {SIZE_MULTIPLE}\u00d7 the trader's average size) and "
        f"PRE_ANNOUNCEMENT (within {ANNOUNCEMENT_WINDOW_HOURS} hours before news on that stock).\n"
        "- **Nothing is rejected:** this is post-trade surveillance. Trades that pass continue as normal and stay on record.\n"
        "- **The AI investigates, a human decides.** Human decisions become memory for later alerts, "
        "but agents only ever see decisions on trades that happened *earlier* (no look-ahead).\n"
        "- **Prototype on synthetic data.**")


def page_upload():
    st.subheader("Upload a trade file")
    st.caption("The file goes to the S3 inbox, which starts the whole pipeline. Nothing else is needed.")
    uploaded = st.file_uploader("Trade file (CSV with trade_id, time, trader_id, instrument, side, quantity, price)",
                                type="csv")
    if uploaded is not None and st.button("Upload and start the pipeline", type="primary"):
        # A timestamp in the name makes every upload a new file, so the same
        # file uploaded twice isn't confused with an S3 repeat notification.
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        name = f"{uploaded.name.removesuffix('.csv')}_{stamp}.csv"
        aws("s3").put_object(Bucket=BUCKET, Key=f"incoming/{name}", Body=uploaded.getvalue(),
                             ContentType="text/csv")
        st.success(f"Uploaded **{name}**. The rules run within seconds; each alert takes about "
                   "10–20 seconds for the agents. Use **Refresh** to watch it arrive.")
        st.cache_data.clear()


def page_files():
    st.subheader("Files loaded")
    files = load_files()
    if not files:
        st.info("No files processed yet. Upload one on the Upload page.")
        return
    st.dataframe(pd.DataFrame(files).drop(columns="results_key"), hide_index=True, width="stretch")


def page_trades():
    st.subheader("Trades")
    st.caption("Every trade in a file, alerted or not. Proof that all trades were checked.")
    files = load_files()
    if not files:
        st.info("No files processed yet.")
        return
    choice = st.selectbox("File", [f["file"] for f in files])
    trades = load_trades(next(f["results_key"] for f in files if f["file"] == choice))
    show = st.radio("Show", ["All", "Alerted only", "Not alerted only"], horizontal=True)
    if show == "Alerted only":
        trades = trades[trades["alerted"] == "yes"]
    elif show == "Not alerted only":
        trades = trades[trades["alerted"] == "no"]
    a, b = st.columns(2)
    a.metric("Trades shown", len(trades))
    b.metric("Alerted", int((trades["alerted"] == "yes").sum()))
    st.dataframe(
        trades.style.apply(lambda row: ["background-color: #FCEBEB" if row["alerted"] == "yes" else ""] * len(row),
                           axis=1),
        hide_index=True, width="stretch")


def page_alerts():
    st.subheader("Alerts")
    reports, decisions = load_reports(), latest_human_decisions()
    if not reports:
        st.info("No alerts analysed yet.")
        return
    table = alert_rows(reports, decisions)
    status = st.multiselect("Status", ["Awaiting review", "Escalated", "Closed by human", "Auto-closed"],
                            default=["Awaiting review", "Escalated", "Closed by human", "Auto-closed"])
    table = table[table["status"].isin(status)].sort_values("score", ascending=False)
    st.dataframe(table, hide_index=True, width="stretch")

    st.markdown("**Metrics**")
    full = alert_rows(reports, decisions)
    m = st.columns(4)
    m[0].metric("Alerts analysed", len(full))
    m[1].metric("Auto-closed", f"{(full['status'] == 'Auto-closed').mean():.0%}")
    m[2].metric("Average score", f"{full['score'].mean():.0f}")
    m[3].metric("Average time per alert", f"{full['seconds'].dropna().mean():.1f} s"
                if full["seconds"].notna().any() else "n/a")
    st.caption("Model cost from CloudWatch tracing: about $0.004 per alert.")


def case_timeline(alert_id, report):
    """The alert's life story, from the event log (the report's day and today)."""
    days = {str(report.get("processed_at", ""))[:10], datetime.now(timezone.utc).date().isoformat()}
    events = [e for d in days if d for e in load_events(d) if e.get("alert_id") == alert_id]
    return sorted(events, key=lambda e: e["logged_at"])


def page_case_review(reviewer):
    st.subheader("Case review")
    reports, decisions = load_reports(), latest_human_decisions()
    if not reports:
        st.info("No alerts analysed yet.")
        return
    table = alert_rows(reports, decisions)
    order = {"Awaiting review": 0, "Escalated": 1, "Closed by human": 2, "Auto-closed": 3}
    table = table.assign(o=table["status"].map(order)).sort_values(["o", "score"], ascending=[True, False])
    labels = [f"{r['alert']} · {r['status']} · score {r['score']} · {r['trader']} {r['trade']}"
              for _, r in table.iterrows()]
    picked = st.selectbox("Alert", labels)
    alert_id = picked.split(" · ")[0]
    report = next(r for r in reports if (r.get("alert_id") or r.get("alert", {}).get("alert_id")) == alert_id)
    alert, risk = alert_for(report), report.get("risk") or {}
    if alert is None:
        st.warning(f"{alert_id} is an older report (made before the dispatcher update), and its trade "
                   "isn't in any results file, so the trade details are missing. You can read the report, "
                   "but to record a decision, upload the trade's file again so it's re-analysed.")
        alert = {}
    trade = alert.get("trade", {})

    top = st.columns(4)
    top[0].metric("Risk score", f"{risk.get('score')} / 100", risk.get("level"), delta_color="off")
    top[1].metric("Status", case_status(report, decisions))
    top[2].metric("Trader", trade.get("trader_id"))
    top[3].metric("Trade", f"{trade.get('side')} {int(trade.get('quantity', 0)):,} {trade.get('instrument')}")
    for hit in alert.get("rules", []):
        st.warning(f"**{hit['rule']}**: {hit['detail']}")

    left, right = st.columns([3, 2])
    with left:
        st.markdown("**Why: the risk agent's reasons, with the evidence they cite**")
        facts = {f["id"]: f for f in report.get("facts", [])}
        for reason in risk.get("reasons", []):
            with st.expander(reason["reason"]):
                for fid in reason.get("fact_ids", []):
                    f = facts.get(fid)
                    if f:
                        st.markdown(f"- **{fid}** *({f['source']})*: {f['statement']}")
        with st.expander("All facts gathered"):
            for f in report.get("facts", []):
                st.markdown(f"- **{f['id']}** *({f['source']})*: {f['statement']}")
        if report.get("unknowns"):
            st.markdown("**Unknowns** (what the agents could not establish)")
            for u in report["unknowns"]:
                st.markdown(f"- {u}")
        with st.expander("Report for human review", expanded=True):
            st.markdown(report.get("report") or "_No report: closed automatically._")

    with right:
        st.markdown("**Case timeline**")
        timeline = case_timeline(alert_id, report)
        for e in timeline:
            st.markdown(f"`{e['logged_at'][11:19]}` **{e['event']}**  \n{e['message']}")
        trade_id = trade.get("trade_id")
        if trade_id in decisions:
            d = decisions[trade_id]
            st.markdown(f"`{d['decided_at'][11:19]}` **HUMAN DECISION: {d['decision'].upper()}**  \n{d.get('note', '')}")
        if not timeline and trade_id not in decisions:
            st.caption("No events logged for this alert.")

        st.divider()
        st.markdown("**Your decision** (human in the loop)")
        with st.form(f"decide-{alert_id}"):
            decision = st.radio("Decision", ["Escalate", "Close (false positive)"])
            reason = st.text_area("Reason (required)")
            submitted = st.form_submit_button("Save decision", type="primary")
        if submitted:
            if not alert.get("trade"):
                st.error("This report has no trade details, so the decision can't be linked to a trade. "
                         "Upload the trade's file again to re-analyse it.")
            elif not reviewer.strip():
                st.error("Enter your name as reviewer in the sidebar first.")
            elif len(reason.strip()) < 10 or len(reason.split()) < 2:
                st.error("Give a real reason: at least two words and 10 characters.")
            else:
                choice = "escalated" if decision == "Escalate" else "closed"
                note = f"{reason.strip()} (reviewer: {reviewer.strip()})"
                ref = memory.save_decision(alert, risk.get("score"), choice, "human", note)
                log_event("console", "HUMAN_DECISION",
                          f"{alert_id}: {choice} by {reviewer.strip()}: {reason.strip()}", alert_id=alert_id)
                st.cache_data.clear()
                st.success(f"Saved as {ref}. Later alerts on {trade.get('trader_id')} will see this decision.")
        if trade_id in decisions:
            st.caption("This alert already has a decision. A new one is added to the audit log, "
                       "and the latest one is what the agents use.")


def page_system_log():
    st.subheader("System log")
    day = st.date_input("Day (UTC)", datetime.now(timezone.utc).date())
    events = sorted(load_events(day.isoformat()), key=lambda e: e["logged_at"], reverse=True)
    if not events:
        st.info("No events on this day.")
        return
    table = pd.DataFrame([{"time": e["logged_at"][11:19], "component": e["component"], "event": e["event"],
                           "alert": e.get("alert_id", ""), "message": e["message"]} for e in events])
    st.dataframe(
        table.style.apply(lambda row: ["color: #A32D2D" if row["event"] == "ERROR" else ""] * len(row), axis=1),
        hide_index=True, width="stretch")


def page_audit_log():
    st.subheader("Audit log")
    st.caption("Every decision ever made, human or system. Append-only: nothing is overwritten.")
    log = load_audit_log()
    if not log:
        st.info("No decisions yet.")
        return
    columns = ["decided_at", "alert_id", "trade_id", "trader_id", "instrument", "rules",
               "risk_score", "decision", "decided_by", "note"]
    table = pd.DataFrame(log)[columns].iloc[::-1]
    st.dataframe(table, hide_index=True, width="stretch")
    st.download_button("Download audit trail (CSV)", table.to_csv(index=False).encode(),
                       file_name="audit_trail.csv", mime="text/csv")


def reset_demo():
    """Clear the demo data: S3 files, the event log and the decisions table."""
    s3 = aws("s3")
    for prefix in ("incoming/", "processed/", "reports/"):
        keys = [{"Key": o["Key"]} for o in list_keys(prefix)]
        for start in range(0, len(keys), 1000):
            s3.delete_objects(Bucket=BUCKET, Delete={"Objects": keys[start:start + 1000]})
    table = events_table()
    scan, kwargs = [], {}
    while True:
        page = table.scan(**kwargs)
        scan += page["Items"]
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    with table.batch_writer() as batch:
        for item in scan:
            batch.delete_item(Key={"log_date": item["log_date"], "sort_key": item["sort_key"]})
    memory.reset()
    st.cache_data.clear()


# ---------------------------------------------------------------------------
# Layout
# ---------------------------------------------------------------------------

st.title("🔎 Trade surveillance console")

with st.sidebar:
    page = st.radio("Page", ["Architecture", "Upload", "Files", "Trades", "Alerts",
                             "Case review", "System log", "Audit log"])
    reviewer = st.text_input("Reviewer name", key="reviewer")
    if st.button("Refresh"):
        st.cache_data.clear()
    st.caption(f"Region {REGION} · bucket {BUCKET}")
    with st.expander("Reset demo"):
        st.caption("Deletes all files, reports, log lines and decisions. For starting a demo clean.")
        if st.checkbox("I understand this deletes the demo data") and st.button("Reset now"):
            reset_demo()
            st.success("Demo data cleared.")

try:
    status_strip()
    st.divider()
    {"Architecture": page_architecture, "Upload": page_upload, "Files": page_files, "Trades": page_trades,
     "Alerts": page_alerts, "Case review": lambda: page_case_review(reviewer),
     "System log": page_system_log, "Audit log": page_audit_log}[page]()
except (NoCredentialsError, ClientError, BotoCoreError) as exc:
    text = str(exc)
    if "expired" in text.lower() or "credential" in text.lower() or "token" in text.lower():
        st.error("Your AWS sign-in has expired or is missing. In a Command Prompt, run "
                 "`aws login --remote`, then click Refresh.")
    else:
        st.error(f"AWS said: {text}")
