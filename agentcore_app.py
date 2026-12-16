"""
Stage 5, step 2: the "front door" that lets AgentCore Runtime run our agents.

AgentCore needs one entry point: a function that receives a request and
returns an answer. That's all this file adds. The agents, tools, prompts,
checks and graph are the SAME files you tested in stage 3.

How a request flows:
    caller (your laptop) --> AgentCore --> handle_alert() below
        --> build_graph() runs context -> risk -> report/close
        --> the result goes back to the caller as JSON

Run it on your laptop first, as a small local web server (step 2a):
    python agentcore_app.py
It listens on http://localhost:8080, the same way it will in AWS.
"""

import os

# Stage 5, step 3: long-term memory lives in DynamoDB, shared by every session
# and by the reviewers' laptops. The local disk is wiped between sessions, so
# it can't hold memory. This must be set BEFORE memory.py is imported, because
# memory.py reads MEMORY_TABLE once, when it loads.
# The agents' IAM role allows Query, GetItem and PutItem on this one table only.
# (This graph has no review step, so in the cloud the agents only READ memory.)
os.environ.setdefault("MEMORY_TABLE", "mini-surveillance-decisions")

# Kept as a fallback for local tests with MEMORY_TABLE switched off.
os.environ.setdefault("MEMORY_DB", "/tmp/memory.db" if os.name != "nt" else
                      os.path.join(os.environ.get("TEMP", "."), "memory.db"))

from bedrock_agentcore.runtime import BedrockAgentCoreApp  # noqa: E402  (AWS's library)

from graph import build_graph  # noqa: E402  (our stage 3 orchestrator, unchanged)
from stage2 import collect_alerts  # noqa: E402

app = BedrockAgentCoreApp()   # the web server AgentCore expects
graph = build_graph()         # built once, reused for every request


@app.entrypoint
def handle_alert(payload):
    """
    AgentCore calls this for every request. The payload is JSON, either:
        {"trade_id": "TR0046"}       look the alert up from the packaged data
        {"alert": {...}}             or send a whole alert
    """
    alert = payload.get("alert")
    if alert is None:
        trade_id = payload.get("trade_id")
        alert = next((a for a in collect_alerts() if a["trade"]["trade_id"] == trade_id), None)
        if alert is None:
            return {"error": f"No alert found for trade {trade_id!r}"}

    result = graph.invoke({"alert": alert, "trace": [], "checks": []})

    # Send back only what the caller needs (the state also holds internal fields).
    return {
        "alert_id": alert["alert_id"],
        "trade_id": alert["trade"]["trade_id"],
        "outcome": result.get("outcome"),
        "risk": result.get("risk"),
        "facts": result.get("facts", []),
        "unknowns": result.get("unknowns", []),
        "report": result.get("report"),
        "trace": result.get("trace", []),
        "checks": result.get("checks", []),
    }


if __name__ == "__main__":
    # AgentCore always uses port 8080 inside AWS. On a laptop, Windows sometimes
    # reserves 8080 for its own features (error 10013), so for local tests you
    # can pick another port:   python agentcore_app.py --port 8090
    import sys
    port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 8080
    print(f"Agents listening on http://localhost:{port}  (Ctrl+C to stop)")
    app.run(port=port)
