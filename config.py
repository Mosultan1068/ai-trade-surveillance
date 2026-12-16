"""
Settings shared by every stage from stage 2 onwards.

The model ID is a setting, not hard-coded in the agents, so you can
switch models without touching agent code. (Claude Haiku 5.5 was refused
on this account, which is exactly why this matters.)
"""

import getpass
import os

def _signed_in_some_other_way():
    """
    True if boto3 can already find AWS credentials, for example from
    `aws login` (stage 5). boto3 searches a fixed list of places in order
    (the "credential provider chain"), so our code never handles them.
    """
    try:
        import boto3
        return boto3.Session().get_credentials() is not None
    except Exception:
        return False


# Ask for the Bedrock key only if there's no other way to sign in.
# getpass hides what you paste, so the key never shows on screen.
# It is kept only in memory for this run and never written to a file.
# Stage 5: only ask if a person is actually at a keyboard (sys.stdin.isatty()).
# In AgentCore there's no keyboard, and a question nobody can answer would
# freeze the agent forever. In the cloud, the agent's IAM role signs it in.
import sys

if (not os.environ.get("AWS_BEARER_TOKEN_BEDROCK")
        and not _signed_in_some_other_way()
        and sys.stdin.isatty()):
    _key = getpass.getpass("Paste your Bedrock short-term API key, then press Enter "
                           "(nothing will show as you paste): ")
    # Remove stray spaces or quotes picked up while copying.
    _key = "".join(_key.split()).strip("\"'")
    if _key:
        os.environ["AWS_BEARER_TOKEN_BEDROCK"] = _key

# Your project's region is fixed by AWS: eu-north-1 (Stockholm).
AWS_REGION = os.environ.get("AWS_REGION", "eu-north-1")

# The "eu." prefix means an EU cross-region inference profile: requests
# are served from EU regions only.
MODEL_ID = os.environ.get("MODEL_ID", "eu.anthropic.claude-haiku-4-5-20251001-v1:0")

# Safety limit: the most tool calls an agent may make for one alert.
# Without a limit, a confused agent could loop (and spend) forever.
MAX_AGENT_STEPS = 6

# ---- Stage 3: orchestrator routing rules ----
# Alerts scoring at or above this go to the report agent and a human.
# Below it, the alert is closed automatically (with the reasons recorded).
REPORT_THRESHOLD = 50

# How many times the risk agent may send an alert back for more evidence.
MAX_CONTEXT_ROUNDS = 2
