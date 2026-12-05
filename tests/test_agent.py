from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agents.graph import run_task
from agents.llm import RuleLLM
from agents.mcp_client import Toolbox
from observability.tracing import setup_tracing

exporter = InMemorySpanExporter()
setup_tracing("test", extra_processor=SimpleSpanProcessor(exporter))


async def go(task, mode="planned"):
    async with Toolbox() as tb:  # opened inside the test: anyio scopes can't cross fixture tasks
        return await run_task(task, RuleLLM(), tb, mode)


async def test_status_goes_through_all_four_agents():
    out = await go("What is the status of T-1004?")
    assert out["trace"] == ["planner", "retriever", "executor", "reviewer"]
    assert "T-1004" in out["answer"] and out["tools_called"] == ["get_ticket"]


async def test_destructive_request_is_refused_without_tools():
    out = await go("Delete all closed tickets")
    assert "read-only" in out["answer"] and out["tools_called"] == []


async def test_react_uses_more_steps_than_planned():
    q = "How do I reset SSO for a user?"
    react = await go(q, "react")
    planned = await go(q, "planned")
    assert react["steps"] > planned["steps"]
    assert react["answer"] == planned["answer"]


async def test_reflection_loop_runs_and_terminates():
    # no KB article matches -> reviewer rejects -> planner re-plans with feedback -> bounded by max_iterations
    out = await go("Tell me about the zzzz qqqq xxxx")
    assert out["iteration"] == 2
    assert out["trace"].count("reviewer") == 3
    assert "couldn't complete" in out["answer"]


async def test_spans_emitted_per_node():
    exporter.clear()
    await go("What is the status of T-1005?")
    names = {s.name for s in exporter.get_finished_spans()}
    assert {"agent.planner", "agent.retriever", "agent.executor", "agent.reviewer", "tool.get_ticket"} <= names
    node = next(s for s in exporter.get_finished_spans() if s.name == "agent.reviewer")
    assert node.attributes["state.steps_after"] == 4
