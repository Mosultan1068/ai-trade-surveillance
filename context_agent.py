"""
Stage 2: the context agent, written by hand.

This is the whole idea of an "agent" in about 40 lines:

    1. Send the model the alert, a job description, and the tool list.
    2. If the model asks for a tool: run it, send back the result, go to 2.
    3. If the model gives a final answer: stop.

That loop is the ReAct pattern (reason, act, observe, repeat). In stage 3
LangGraph will run this loop for us, but writing it once by hand means
you'll know exactly what the framework is doing underneath.
"""

import json

import boto3

from config import AWS_REGION, MAX_AGENT_STEPS, MODEL_ID
from tools import TOOL_SPECS, run_tool

SYSTEM_PROMPT = """You are the context agent in a trade surveillance team at a UK bank.

A detection rule has flagged a trade. Your job is to gather the context a
risk analyst needs to judge it, using the tools available. You do not decide
whether the trade is suspicious; you only establish the facts.

When you have enough, reply with a short context summary (no more than 8 bullet
points) covering: how the trade compares with the trader's normal behaviour,
any relevant past cases and their outcomes, and whether the trade fits a
pattern of regular trading. Stick to facts from the tools."""


def describe_alert(alert):
    t = alert["trade"]
    lines = [
        f"Alert {alert['alert_id']}",
        f"Trade {t['trade_id']} at {t['time']}: trader {t['trader_id']} "
        f"{t['side']} {t['quantity']:,} {t['instrument']} @ {t['price']}",
        "Rules broken:",
    ] + [f"- {hit['rule']}: {hit['detail']}" for hit in alert["rules"]]
    return "\n".join(lines)


def run_context_agent(alert, client=None, verbose=True):
    """Run the agent loop for one alert. Returns the summary and the steps taken."""
    client = client or boto3.client("bedrock-runtime", region_name=AWS_REGION)
    messages = [{"role": "user", "content": [{"text": describe_alert(alert)}]}]
    steps = []

    for step in range(1, MAX_AGENT_STEPS + 2):
        response = client.converse(
            modelId=MODEL_ID,
            system=[{"text": SYSTEM_PROMPT}],
            messages=messages,
            toolConfig={"tools": TOOL_SPECS},
            inferenceConfig={"maxTokens": 800, "temperature": 0},
        )
        reply = response["output"]["message"]
        messages.append(reply)  # the conversation is the agent's short-term memory

        # Show any reasoning the model wrote before acting.
        for block in reply["content"]:
            if "text" in block and verbose and response["stopReason"] == "tool_use":
                print(f"   thinking: {block['text'].strip()}")

        if response["stopReason"] != "tool_use":
            summary = "".join(b.get("text", "") for b in reply["content"]).strip()
            return {"summary": summary, "steps": steps}

        if step > MAX_AGENT_STEPS:
            return {"summary": "Stopped: reached the step limit without finishing.", "steps": steps}

        # The model asked for one or more tools. Run each and send the results back.
        results = []
        for block in reply["content"]:
            if "toolUse" not in block:
                continue
            call = block["toolUse"]
            output = run_tool(call["name"], call["input"])
            steps.append({"tool": call["name"], "input": call["input"], "output": output})
            if verbose:
                print(f"   step {len(steps)}: {call['name']}({json.dumps(call['input'])})")
                print(f"           -> {json.dumps(output)[:160]}")
            results.append({"toolResult": {
                "toolUseId": call["toolUseId"],
                "content": [{"json": output}],
            }})
        messages.append({"role": "user", "content": results})

    return {"summary": "Stopped unexpectedly.", "steps": steps}
