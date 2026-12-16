# Rules flag it, AI investigates, humans decide

[![tests](https://github.com/Mosultan1068/ai-trade-surveillance/actions/workflows/tests.yml/badge.svg)](https://github.com/Mosultan1068/ai-trade-surveillance/actions/workflows/tests.yml)

An AI-assisted **trade surveillance** prototype on AWS. It looks for possible
**market abuse** (insider dealing, market manipulation) in post-trade data:
deterministic rules flag unusual trades, a team of AI agents investigates them,
and a human analyst makes the final decision, which the system remembers for
later cases.

> **Prototype on synthetic data.** Every part runs end to end on AWS, but it is
> a learning and demonstration project, not a production system.

![The life of a trade](docs/life-of-a-trade.png)

## The life of a trade

| Stage | Step | What happens | Technology |
|---|---|---|---|
| **Automatic: detect** | 1 | A trade file lands in the inbox: the only trigger | Amazon S3 |
| | 2 | Rules check **every** trade; most pass and carry on as normal | AWS Lambda + `rules.py` |
| | 3 | Flagged trades wait in a queue, two at a time, with retries | Amazon SQS |
| **AI: investigate** | 4 | Three agents gather facts, score risk citing evidence, and write a report | LangGraph on Amazon Bedrock AgentCore, Claude |
| | 5 | Low-risk alerts close automatically with a reason; high-risk ones go to a human | S3 (reports) |
| **Human: decide and learn** | 6 | An analyst reviews the case and escalates or closes it, with a reason | Streamlit console |
| | 7 | The decision becomes memory: later alerts retrieve it as evidence | Amazon DynamoDB |

Every step is logged (a DynamoDB event log) and timed (OpenTelemetry traces in CloudWatch).

**Nothing is rejected.** This is post-trade surveillance: trades have already
executed. A flag means "investigate", not "block". Blocking orders is the job
of pre-trade controls, a different system.

## The rules

| Rule | Flags a trade when… |
|---|---|
| `LARGE_SIZE` | its quantity is more than **5×** the trader's average |
| `PRE_ANNOUNCEMENT` | it is in a stock up to **2 hours before** news about that stock |

Rules are plain Python functions in `rules.py`: adding, removing or tuning one
does not touch the rest of the pipeline.

## The AI agents

| Agent | Job |
|---|---|
| **Context** | Calls tools (trader baseline, earlier activity, past cases) and records numbered facts |
| **Risk** | Scores 0 to 100; every reason must cite fact IDs, checked in code |
| **Report** | Writes the case summary for the human reviewer |

LangGraph keeps the routing **deterministic**: loops are bounded, the risk
form is forced and validated, and model temperature is 0 so repeated runs agree.

## Design decisions worth knowing

- **No look-ahead.** Agents only see trades and decisions from *before* the
  alert's time. In DynamoDB this is enforced by the sort key
  (`trade_time#trade_id#decided_at`).
- **Only humans teach the system.** Automatic closures are kept in the audit log
  but never used as evidence, so the system can't learn from its own output.
- **Append-only audit log.** Decisions are never overwritten; the latest human
  decision on a trade is the one the agents use.
- **Least-privilege IAM.** The agents' role may read and add decision records on
  one table only; the Lambdas' role may read `incoming/`, write `reports/` and
  `processed/`, use one queue and call one agent.
- **Decoupled with a queue.** Fast rules (milliseconds) are separated from slow
  AI analysis (seconds), with a concurrency cap of 2 and automatic retries.
- **Idempotent alert IDs.** `AL-<trade_id>`, so a repeated S3 event can't create
  a duplicate case.

## Results from testing

- About **7 seconds** per investigation on average (18 s at P90, for cases needing a second round)
- About **$0.004** of model usage per alert (CloudWatch tracing)
- 0 errors across the traced runs

## Repository layout

| File | Purpose |
|---|---|
| `make_data.py`, `data/` | Synthetic trades, trader baselines, announcements, past cases |
| `rules.py` | The detection rules |
| `feed.py`, `main.py` | Stage 1: the trade feed and rules on a laptop |
| `tools.py`, `context_agent.py`, `stage2.py` | Stage 2: one agent with tools |
| `llm.py`, `agents.py`, `graph.py`, `stage3.py` | Stage 3: three agents orchestrated with LangGraph |
| `memory.py`, `stage4.py` | Stage 4: memory (SQLite or DynamoDB) and human review |
| `agentcore_app.py`, `call_agent.py` | Stage 5: the agents' front door on AgentCore, and a caller |
| `lambda_rules.py`, `lambda_dispatch.py`, `event_log.py`, `build_lambdas.py` | Stage 5: the automatic pipeline |
| `lambda-*.json`, `s3-notification.json` | IAM policies and the S3 trigger |
| `console.py` | The Streamlit review console |
| `tests/` | Automated tests, run by GitHub Actions on every push |

## Running it

Requirements: Python 3.12+, an AWS account with Bedrock access, and the AWS CLI
(`aws login`).

```bash
pip install -r requirements-dev.txt
python make_data.py          # create the synthetic data
python main.py               # stage 1: rules only, no AWS needed
python stage3.py             # stage 3: the agents (needs Bedrock)
streamlit run console.py     # the console (needs the AWS pipeline deployed)
pytest                       # the tests
```

## Known limits and next steps

- Synthetic data, one trading day, two rules
- No alert yet when an expected file **doesn't** arrive (a "missing file" alarm)
- A duplicate-event check before dispatching, to avoid paying twice for a repeat
- Rules selected by asset class (equities, options, FX, bonds)
- Infrastructure as code (AWS CDK or Terraform) and separate dev/test/prod environments
- "Find similar past cases" with embeddings

## Built with

Python · LangGraph · Amazon Bedrock (Claude) · Amazon Bedrock AgentCore ·
AWS Lambda · Amazon S3 · Amazon SQS · Amazon DynamoDB · Amazon CloudWatch ·
OpenTelemetry · Streamlit
