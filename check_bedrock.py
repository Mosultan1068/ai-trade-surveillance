"""
Check your laptop can reach Claude in Bedrock, and show HOW it signed in.

    python check_bedrock.py

Works with either sign-in method:
  - the daily Bedrock key (stages 2 to 4): set AWS_BEARER_TOKEN_BEDROCK
  - aws login (stage 5): sign in once in the browser, nothing to paste
"""

import os

import boto3

from config import AWS_REGION, MODEL_ID

if os.environ.get("AWS_BEARER_TOKEN_BEDROCK"):
    method = "Bedrock short-term key (AWS_BEARER_TOKEN_BEDROCK)"
else:
    creds = boto3.Session().get_credentials()
    method = f"AWS credentials from: {creds.method}" if creds else "none found"

client = boto3.client("bedrock-runtime", region_name=AWS_REGION)
response = client.converse(
    modelId=MODEL_ID,
    messages=[{"role": "user", "content": [{"text": "Reply in one short sentence: are you working?"}]}],
)

print("Signed in with:", method)
print("Model:  ", MODEL_ID)
print("Region: ", AWS_REGION)
print("Reply:  ", response["output"]["message"]["content"][0]["text"])
print("Tokens: ", response["usage"])
