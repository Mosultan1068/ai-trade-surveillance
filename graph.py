"""
Stage 3: the orchestrator, built as a LangGraph state graph.

    START -> context -> risk --(route)--> report -> END
                ^           |
                |           +--> close -> END
                +-- more evidence (at most MAX_CONTEXT_ROUNDS)

Design choice worth noticing: the ROUTING is plain code, not an LLM.
The agents do the thinking; the graph decides where the alert goes next,
using rules you can read, test and show to an auditor. In a regulated
setting that predictability is a feature, not a limitation.
"""

import operator
from typing import Annotated, Optional, TypedDict

from langgraph.graph import END, START, StateGraph

from agents import (close_alert, context_agent, human_review, record_decision,
                    report_agent, risk_agent)
from config import MAX_CONTEXT_ROUNDS, REPORT_THRESHOLD


class AlertState(TypedDict, total=False):
    """Everything known about one alert. This is the agents' shared short-term memory."""
    alert: dict
    facts: list                  # from the context agent, numbered F1, F2, ...
    new_facts: int               # how many facts the LAST context round added (used by FIX 2)
    unknowns: list
    context_rounds: int
    evidence_request: Optional[str]
    risk: dict                   # from the risk agent
    report: str                  # from the report agent
    outcome: str
    decision: str                # stage 4: 'escalated', 'closed' or 'auto-closed'
    decided_by: str              # stage 4: 'human' or 'system'
    reviewer_note: str           # stage 4: the reviewer's reason
    case_id: str                 # stage 4: the ID saved in long-term memory
    # Annotated with operator.add: each node's entries are APPENDED, not replaced,
    # so these build up into a full record of what happened.
    trace: Annotated[list, operator.add]
    checks: Annotated[list, operator.add]


def worth_another_round(state):
    """
    FIX 2 (part b): should the alert go back to the context agent?

    All three conditions must hold:
      1. the risk agent asked for more evidence,
      2. we haven't used up the allowed rounds, and
      3. the last context round actually found something new.

    Condition 3 is the safety net. Even with a better prompt, the risk agent
    may still ask for something no tool can find. If the last round came back
    empty-handed, another round will too, so the code stops the loop instead of
    trusting the model to stop asking. Prompt first, code check second.
    """
    asked = bool(state.get("evidence_request"))
    rounds_left = state.get("context_rounds", 0) < MAX_CONTEXT_ROUNDS
    last_round_helped = state.get("new_facts", 0) > 0
    return asked and rounds_left and last_round_helped


def route_after_risk(state):
    """The orchestrator's decision. Plain, readable rules."""
    if worth_another_round(state):
        return "context"   # loop back for more evidence
    if state["risk"]["score"] >= REPORT_THRESHOLD:
        return "report"    # serious enough for a human
    return "close"         # low risk: close and record why


def build_graph(with_review=False, checkpointer=None):
    """
    Stage 3:  build_graph()
    Stage 4:  build_graph(with_review=True, checkpointer=...)

    Stage 4 adds two steps at the end:

        report -> human_review -> record -> END
        close  ----------------> record -> END

    A checkpointer is required for human review: it saves the state when the
    graph pauses, so it can be resumed later.
    """
    graph = StateGraph(AlertState)
    graph.add_node("context", context_agent)
    graph.add_node("risk", risk_agent)
    graph.add_node("report", report_agent)
    graph.add_node("close", close_alert)

    graph.add_edge(START, "context")
    graph.add_edge("context", "risk")
    graph.add_conditional_edges("risk", route_after_risk,
                                {"context": "context", "report": "report", "close": "close"})

    if with_review:
        graph.add_node("human_review", human_review)
        graph.add_node("record", record_decision)
        graph.add_edge("report", "human_review")
        graph.add_edge("human_review", "record")
        graph.add_edge("close", "record")
        graph.add_edge("record", END)
    else:
        graph.add_edge("report", END)
        graph.add_edge("close", END)
    return graph.compile(checkpointer=checkpointer)
