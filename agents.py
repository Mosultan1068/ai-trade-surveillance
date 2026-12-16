"""
Stage 3: the three agents, each a LangGraph node.

A node is a plain function: it receives the shared state (everything
known about this alert so far) and returns only the parts it changes.
LangGraph merges those changes into the state and passes it on.

Each agent has ONE job, and its output is checked by code before the
next agent sees it. That fixes the problems we saw in stage 2:

  context agent  facts only, each tagged with where it came from
  risk agent     the only one allowed to judge; must cite facts by ID
  report agent   writes for the human, using only facts and the risk view
"""

import json
import re

import llm
from config import MAX_AGENT_STEPS, MAX_CONTEXT_ROUNDS
from context_agent import describe_alert  # reused from stage 2
from tools import TOOL_SPECS, run_tool

VALID_SOURCES = {"alert", "get_trader_baseline", "get_past_cases", "get_trader_activity"}


# ======================================================================
# 1. Context agent: gathers facts (same tool loop as stage 2, stricter output)
# ======================================================================

SUBMIT_FACTS = {"toolSpec": {
    "name": "submit_facts",
    "description": "Hand in your findings. Call this once, when you have enough facts.",
    "inputSchema": {"json": {
        "type": "object",
        "properties": {
            "facts": {
                "type": "array",
                "description": "Short factual statements, each from one source.",
                "items": {"type": "object", "properties": {
                    "statement": {"type": "string"},
                    "source": {"type": "string",
                               "enum": sorted(VALID_SOURCES),
                               "description": "Where the fact came from"},
                }, "required": ["statement", "source"]},
            },
            "unknowns": {"type": "array", "items": {"type": "string"},
                         "description": "Relevant things the tools could not tell you."},
        },
        "required": ["facts", "unknowns"],
    }},
}}

CONTEXT_PROMPT = """You are the context agent in a trade surveillance team at a UK bank.
A detection rule has flagged a trade. Gather the facts a risk analyst needs,
using the tools available. You establish facts only: no opinions, no risk
judgements, no recommendations.

Every fact must come from the alert itself or from a tool result. If something
relevant isn't available from the tools, list it under unknowns instead of guessing.
When you have enough, call submit_facts."""


def context_agent(state):
    prompt = describe_alert(state["alert"])
    if state.get("evidence_request"):
        # FIX 1 (part a): in round 2 the agent is shown what's already known
        # and told to hand in ONLY new facts. In the first test run it
        # resubmitted everything, which is how F7-F14 duplicated F1-F6.
        prompt += ("\n\nThe risk analyst has asked for more evidence:\n"
                   f"{state['evidence_request']}\n\nFacts already known (do NOT submit these again):\n"
                   + "\n".join(f"- {f['id']}: {f['statement']}" for f in state.get("facts", []))
                   + "\n\nSubmit only NEW facts. If the tools can't provide anything new, "
                     "submit an empty facts list.")
    messages = [{"role": "user", "content": [{"text": prompt}]}]

    for _ in range(MAX_AGENT_STEPS + 1):
        response = llm.converse(CONTEXT_PROMPT, messages, tools=TOOL_SPECS + [SUBMIT_FACTS])
        messages.append(response["output"]["message"])
        calls = llm.tool_calls(response)

        submitted = next((c for c in calls if c["name"] == "submit_facts"), None)
        if submitted:
            return _accept_facts(state, submitted["input"])
        if not calls:  # answered in prose instead of submitting: nudge once more
            messages.append({"role": "user", "content": [{"text": "Please call submit_facts."}]})
            continue

        results = []
        for call in calls:
            # Stage 4: pass the alert's time (so tools can't look ahead) and its
            # trade ID (so the trade isn't counted as its own history).
            trade = state["alert"]["trade"]
            output = run_tool(call["name"], call["input"],
                              alert_time=trade["time"], current_trade_id=trade["trade_id"])
            results.append({"toolResult": {"toolUseId": call["toolUseId"],
                                           "content": [{"json": output}]}})
        messages.append({"role": "user", "content": results})

    return {"trace": ["context: stopped at step limit"], "checks": ["Context agent hit its step limit"]}


def _normalise(text):
    """
    Reduce a statement to a simple comparison key: lower case, punctuation
    and extra spaces removed. So "Trader T001's average is 1,000." and
    "trader t001s average is 1000" count as the same fact.

    Limitation, worth knowing: this only catches facts worded the SAME way.
    A reworded duplicate ("T001 normally trades about 1,000 shares") slips
    through. Catching those needs comparison by meaning, which is exactly
    what embeddings are for (see the vector store section of the plan).
    """
    text = text.lower().replace(",", "").replace("'", "")  # "2,500" -> "2500", "t004's" -> "t004s"
    return re.sub(r"[^a-z0-9]+", " ", text).strip()        # other punctuation becomes a space


def _accept_facts(state, submitted):
    """
    Code-side checks on the context agent's output, before anyone else sees it.

    Check 1: keep only facts with a known source (from stage 3's first version).
    Check 2 (FIX 1, part b): skip any fact we already have. The prompt asks the
    agent not to repeat itself, but prompts are requests, not guarantees, so
    the code enforces it as well. This is the "belt and braces" pattern: ask
    the model nicely, then check anyway.
    """
    existing = state.get("facts", [])
    seen = {_normalise(f["statement"]) for f in existing}  # what we already know
    checks, new, repeats = [], [], 0

    for f in submitted.get("facts", []):
        if f.get("source") not in VALID_SOURCES:
            checks.append(f"Dropped a fact with unknown source: {f.get('statement', '')[:60]}")
            continue
        key = _normalise(f.get("statement", ""))
        if key in seen:          # a repeat: count it, but don't add it
            repeats += 1
            continue
        seen.add(key)            # also stops repeats WITHIN this submission
        new.append({"id": f"F{len(existing) + len(new) + 1}", **f})

    if repeats:
        checks.append(f"Ignored {repeats} repeated fact(s) from the context agent")

    rounds = state.get("context_rounds", 0) + 1
    return {
        "facts": existing + new,
        "new_facts": len(new),   # FIX 2 uses this: did this round find anything new?
        "unknowns": submitted.get("unknowns", []),
        "context_rounds": rounds,
        "evidence_request": None,
        "checks": checks,
        "trace": [f"context (round {rounds}): {len(new)} new facts"
                  + (f", {repeats} repeats ignored" if repeats else "")],
    }


# ======================================================================
# 2. Risk agent: the only judge. Structured output via a forced "form" tool.
# ======================================================================

RISK_FORM = {"toolSpec": {
    "name": "record_risk_assessment",
    "description": "Record your risk assessment of the alert.",
    "inputSchema": {"json": {
        "type": "object",
        "properties": {
            "score": {"type": "integer", "minimum": 0, "maximum": 100,
                      "description": "0 = clearly innocent, 100 = clearly suspicious"},
            "level": {"type": "string", "enum": ["LOW", "MEDIUM", "HIGH"]},
            "reasons": {"type": "array", "items": {"type": "object", "properties": {
                "reason": {"type": "string"},
                "fact_ids": {"type": "array", "items": {"type": "string"},
                             "description": "IDs of the facts this reason rests on, e.g. F2"},
            }, "required": ["reason", "fact_ids"]}},
            "needs_more_evidence": {"type": "boolean"},
            "evidence_request": {"type": "string",
                                 "description": "If more evidence is needed, exactly what to look up"},
        },
        "required": ["score", "level", "reasons", "needs_more_evidence"],
    }},
}}

# FIX 2 (part a): tell the risk agent what CAN be looked up.
# In the first test run it asked for trader communications, client
# instructions and whether the news was public. No tool can supply those,
# so round 2 found nothing and every alert looped for nothing.
# An agent asks for what it would LIKE to know; it needs telling what the
# system CAN provide. The list is built from the tool descriptions in
# tools.py, so if you add a tool, the risk agent learns about it automatically.
LOOKUP_CAPABILITIES = "\n".join(f"- {spec['toolSpec']['description']}" for spec in TOOL_SPECS)

RISK_PROMPT = f"""You are the risk scoring agent in a trade surveillance team at a UK bank,
working under UK MAR. Judge how suspicious the flagged trade is, using ONLY the
numbered facts provided. Every reason must cite the fact IDs it rests on.
Do not use outside knowledge or assume facts you were not given.

The context agent can look up ONLY the following:
{LOOKUP_CAPABILITIES}

Set needs_more_evidence to true only if one of those lookups could give a
specific fact, not already provided, that would change your score. Information
outside that list (communications, client instructions, positions, whether news
was public) cannot be obtained here: treat it as unknown, mention it in your
reasons if it matters, and do not request it.
Record your assessment with record_risk_assessment."""


def risk_agent(state):
    facts = "\n".join(f"{f['id']} [{f['source']}]: {f['statement']}" for f in state["facts"])
    unknowns = "\n".join(f"- {u}" for u in state.get("unknowns", [])) or "- none"
    prompt = f"{describe_alert(state['alert'])}\n\nFacts:\n{facts}\n\nNot known:\n{unknowns}"

    response = llm.converse(RISK_PROMPT, [{"role": "user", "content": [{"text": prompt}]}],
                            tools=[RISK_FORM], force_tool="record_risk_assessment")
    # Take the risk form specifically, never just "whatever came back first".
    forms = [c for c in llm.tool_calls(response) if c["name"] == "record_risk_assessment"]
    if not forms:
        raise RuntimeError("Risk agent did not return a risk assessment form")
    risk = forms[0]["input"]

    # Code-side checks: the model's output is a claim, not a fact.
    checks = []
    known_ids = {f["id"] for f in state["facts"]}
    for r in risk.get("reasons", []):
        missing = [i for i in r.get("fact_ids", []) if i not in known_ids]
        if missing:
            checks.append(f"Risk reason cites facts that don't exist: {missing}")
        if not r.get("fact_ids"):
            checks.append(f"Risk reason cites no facts: {r.get('reason', '')[:60]}")
    risk["score"] = max(0, min(100, int(risk.get("score", 0))))

    note = ""
    if risk.get("needs_more_evidence"):
        note = ", asked for more evidence"
        # The orchestrator (graph.py) will decline the request in these two cases.
        # Say so in the trace, with the reason, so a reviewer can see that the
        # agent asked and why the system said no. (Audit trails need the "why".)
        if state.get("context_rounds", 0) >= MAX_CONTEXT_ROUNDS:
            note += " (declined: round limit reached)"
        elif state.get("new_facts", 0) == 0:
            note += " (declined: last round found nothing new)"
    return {
        "risk": risk,
        "evidence_request": risk.get("evidence_request") if risk.get("needs_more_evidence") else None,
        "checks": checks,
        "trace": [f"risk: score {risk['score']} ({risk.get('level')}){note}"],
    }


# ======================================================================
# 3. Report agent: writes for the human reviewer. No tools at all.
# ======================================================================

REPORT_PROMPT = """You write case summaries for a human surveillance analyst at a UK bank.
Using ONLY the facts and risk assessment given, write a summary of at most
150 words: what was flagged, the key facts (cite fact IDs), the risk score and
its main reasons, and anything unknown. Do not add new facts or recommendations.
End with exactly: "Decision required: escalate or close." """


def report_agent(state):
    payload = {
        "alert": describe_alert(state["alert"]),
        "facts": state["facts"],
        "unknowns": state.get("unknowns", []),
        "risk": state["risk"],
    }
    response = llm.converse(REPORT_PROMPT, [{"role": "user", "content": [
        {"text": json.dumps(payload, indent=1)}]}], max_tokens=500)
    text = "".join(b.get("text", "") for b in response["output"]["message"]["content"]).strip()
    return {"report": text, "outcome": "Sent to human review", "trace": ["report: summary written"]}


# ======================================================================
# 4. Close: not an agent, just a record. Low-risk alerts end here.
# ======================================================================

def close_alert(state):
    return {"outcome": f"Closed automatically: risk score {state['risk']['score']}",
            "decision": "auto-closed", "decided_by": "system",
            "reviewer_note": "Risk score below the report threshold",
            "trace": ["close: low risk, no report needed"]}


# ======================================================================
# 5. Human review (stage 4): the graph PAUSES here and waits for a person.
# ======================================================================

def human_review(state):
    """
    interrupt() stops the graph and hands the report to whoever is running it.
    The checkpointer saves the whole state, so the case can wait: minutes,
    or days, even across a restart. When the reviewer answers, the graph
    resumes right here, and interrupt() returns their answer.

    This is the trust boundary from the original design, in code: no alert
    is escalated without a person deciding.
    """
    from langgraph.types import interrupt  # LangGraph's pause button

    answer = interrupt({
        "alert_id": state["alert"]["alert_id"],
        "risk_score": state["risk"]["score"],
        "report": state["report"],
    })

    decision = answer.get("decision")
    if decision not in ("escalated", "closed"):  # check the human's input too
        decision = "escalated"                   # when unclear, err on the side of caution
    return {"decision": decision, "decided_by": "human",
            "reviewer_note": answer.get("note", ""),
            "outcome": f"Human reviewer: {decision}",
            "trace": [f"human review: {decision}"]}


# ======================================================================
# 6. Record (stage 4): save every outcome to long-term memory.
# ======================================================================

def record_decision(state):
    """
    Every alert ends here, whether a person or the system decided. The
    decision goes into memory.db, and from then on get_past_cases returns it,
    so the agents see it the next time this trader is flagged.
    That's the feedback loop: the system learns from its reviewers.
    """
    import memory

    case_id = memory.save_decision(state["alert"], state["risk"]["score"],
                                   state["decision"], state["decided_by"],
                                   state.get("reviewer_note", ""))
    return {"case_id": case_id, "trace": [f"memory: saved as {case_id}"]}
