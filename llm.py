"""
Stage 3: one place that talks to Claude in Bedrock.

Every agent calls Claude through here, so the client is created once
and tests can swap in a stand-in model by setting llm.client.
"""

import boto3

from config import AWS_REGION, MODEL_ID

client = None  # created on first use


def converse(system, messages, tools=None, force_tool=None, max_tokens=1000):
    """
    One call to Claude.

    tools       the tool list the model may use
    force_tool  name of a tool the model MUST call. This is how we get
                structured output: the "tool" is really a form to fill in,
                and its input schema is the structure we want back.
    """
    global client
    if client is None:
        client = boto3.client("bedrock-runtime", region_name=AWS_REGION)

    request = {
        "modelId": MODEL_ID,
        "system": [{"text": system}],
        "messages": messages,
        "inferenceConfig": {"maxTokens": max_tokens, "temperature": 0},
    }
    if tools:
        request["toolConfig"] = {"tools": tools}
        if force_tool:
            request["toolConfig"]["toolChoice"] = {"tool": {"name": force_tool}}
    return client.converse(**request)


def tool_calls(response):
    """The tool calls in a response, as a list of {toolUseId, name, input}."""
    return [b["toolUse"] for b in response["output"]["message"]["content"] if "toolUse" in b]
