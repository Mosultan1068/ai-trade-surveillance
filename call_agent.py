"""
Stage 5: the caller. Sends an alert to the agents and prints the result.

    python call_agent.py TR0046 --local               agents on your laptop (step 2a)
    python call_agent.py TR0046 --local --port 8090   if the server uses another port
    python call_agent.py TR0046 --cloud               agents in AgentCore (step 2d)

Trades to try: TR0046 (T001), TR0067 (T004), TR0110 (T005), TR0165 (T001 again).
"""

import json
import sys
import urllib.request

from stage3 import show
from stage2 import collect_alerts


def call_local(payload, port=8080):
    """Exactly what AgentCore does: an HTTP POST to /invocations with JSON."""
    request = urllib.request.Request(
        f"http://localhost:{port}/invocations",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=300) as response:
        return json.loads(response.read())


def agent_arn():
    """The cloud address of our agents. 'agentcore deploy' wrote it into
    .bedrock_agentcore.yaml; we read that one line instead of copying it by hand."""
    with open(".bedrock_agentcore.yaml", encoding="utf-8") as f:
        for line in f:
            if line.strip().startswith("agent_arn:"):
                value = line.split(":", 1)[1].strip().strip("'\"")
                if value and value != "null":
                    return value
    sys.exit("No agent_arn in .bedrock_agentcore.yaml. Run 'agentcore deploy' first.")


def call_cloud(payload):
    """The same JSON as call_local, but sent to AgentCore through the AWS API.

    No URL or port: boto3 signs the request with your 'aws login' identity
    (IAM authorisation), and AgentCore passes the payload to our entrypoint.
    """
    import uuid
    import boto3
    from config import AWS_REGION

    client = boto3.client("bedrock-agentcore", region_name=AWS_REGION)
    arn = agent_arn()
    session_id = str(uuid.uuid4())   # a new, separate session for every alert (33+ chars)
    response = client.invoke_agent_runtime(
        agentRuntimeArn=arn,
        runtimeSessionId=session_id,
        contentType="application/json",
        accept="application/json",
        payload=json.dumps(payload).encode(),
    )
    result = json.loads(response["response"].read())

    # Close the session straight away instead of letting it sit idle for
    # 5 minutes (idle sessions still bill a little for memory).
    try:
        client.stop_runtime_session(agentRuntimeArn=arn, runtimeSessionId=session_id)
    except Exception:
        pass   # already stopped: nothing to tidy up
    return result


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    trade_id = sys.argv[1]
    payload = {"trade_id": trade_id}

    if "--cloud" in sys.argv:
        print(f"Sending trade {trade_id} to the agents in AgentCore (eu-north-1)...")
        try:
            result = call_cloud(payload)
        except Exception as exc:
            sys.exit(f"The cloud call failed: {exc}\n"
                     "If it mentions expired or missing credentials, run 'aws login' and try again.")
    else:
        # Must match the port the server was started with (python agentcore_app.py --port N).
        port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 8080
        print(f"Sending trade {trade_id} to the agents on this laptop (localhost:{port})...")
        try:
            result = call_local(payload, port)
        except OSError as exc:
            sys.exit(f"Couldn't reach the agents: {exc}\n"
                     f"Is 'python agentcore_app.py --port {port}' running in another "
                     "Command Prompt window, on the same port?")

    if "error" in result:
        sys.exit(result["error"])
    alert = next(a for a in collect_alerts() if a["trade"]["trade_id"] == trade_id)
    show(alert, result)   # same printout as stage 3


if __name__ == "__main__":
    main()
