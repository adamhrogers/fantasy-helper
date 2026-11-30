"""The `baseline` writer graph (M4 A2): write a draft through the gateway, then measure its shape.

Two nodes. `write` makes the one model call, through `Gateway` (which owns retries, budget, cost
and tracing). `measure` checks what the schema can't carry: lengths, counts, repeated ids and ids
that aren't on the sheet. Nothing here checks whether the words are true; that is the guardrails'
job (A3), so a draft from this graph is "not checked".

The graph itself runs with tracing off: only the gateway's attempts are traced, through the
attempt tracer that checks delivery. LangGraph's own runs would otherwise go to LangSmith from the
environment, untagged and unchecked.
"""

from dataclasses import dataclass
from typing import Any, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph

from fantasy_helper.brain.gateway import BrainRequest, GatewayResult
from fantasy_helper.domain.drafts import ReportDraft
from fantasy_helper.observability.tracing import untraced


class RunsRequests(Protocol):
    def run(self, request: BrainRequest) -> GatewayResult: ...


class _State(TypedDict, total=False):
    request: BrainRequest
    known: frozenset[str]
    result: GatewayResult
    draft: ReportDraft | None
    problems: tuple[str, ...]


@dataclass(frozen=True)
class DraftOutcome:
    result: GatewayResult
    draft: ReportDraft | None  # None unless the call succeeded
    problems: tuple[str, ...]  # shape problems and unknown ids; empty when it looks fine


def build_baseline_graph(gateway: RunsRequests) -> Any:
    def write(state: _State) -> _State:
        return {"result": gateway.run(state["request"])}

    def after_write(state: _State) -> str:
        return "measure" if state["result"].ok else END

    def measure(state: _State) -> _State:
        answer = state["result"].answer
        if not isinstance(answer, ReportDraft):
            return {"draft": None, "problems": ("the answer is not a report draft",)}
        unknown = answer.unknown_candidates(state["known"])
        problems = answer.shape_problems() + tuple(
            f"item names {cid!r}, which isn't on the sheet" for cid in unknown
        )
        return {"draft": answer, "problems": problems}

    graph = StateGraph(_State)
    graph.add_node("write", write)
    graph.add_node("measure", measure)
    graph.add_edge(START, "write")
    graph.add_conditional_edges("write", after_write, ["measure", END])
    graph.add_edge("measure", END)
    return graph.compile()


def run_baseline(
    gateway: RunsRequests, request: BrainRequest, known: frozenset[str]
) -> DraftOutcome:
    """One draft for one request. `known` is the sheet's candidate ids."""
    graph = build_baseline_graph(gateway)
    state: _State = untraced(lambda: graph.invoke({"request": request, "known": known}))
    return DraftOutcome(
        result=state["result"],
        draft=state.get("draft"),
        problems=state.get("problems", ()),
    )
