"""Hierarchical multi-agent graph: planner -> retriever -> tool-executor -> reviewer (with reflection loop).

mode="react"   : classic ReAct. The planner is re-entered between every tool call (think -> act -> observe).
mode="planned" : plan-and-execute. Planner emits a batched plan once, retriever/executor run it in one pass,
                 and the reviewer skips the LLM reflection call when deterministic grounding checks pass.
`steps` counts node executions; it is the number we track in traces/evals.
"""
from __future__ import annotations

import re
import time
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from observability.tracing import traced_node, traced_router

from .llm import LLM, TOOL_KIND
from .mcp_client import ToolError, Toolbox


class State(TypedDict, total=False):
    task: str
    task_type: str
    refuse: bool
    plan: list[dict]
    cursor: int
    evidence: list[dict]
    history: list[dict]
    draft: str
    review: dict
    feedback: str
    iteration: int
    steps: int
    llm_calls: int
    trace: list[str]
    answer: str


_REF = re.compile(r"\{\{(\d+)\.([\w.]+)\}\}")


def _resolve(value: Any, evidence: list[dict]) -> Any:
    if isinstance(value, dict):
        return {k: _resolve(v, evidence) for k, v in value.items()}
    if not isinstance(value, str):
        return value

    def sub(m: re.Match) -> str:
        cur: Any = evidence[int(m.group(1))]["result"]
        for part in m.group(2).split("."):
            cur = cur[int(part)] if isinstance(cur, list) else cur[part]
        return str(cur)
    return _REF.sub(sub, value)


def initial_state(task: str) -> State:
    return State(task=task, plan=[], cursor=0, evidence=[], history=[], iteration=0,
                 steps=0, llm_calls=0, trace=[], feedback="", refuse=False)


def build_graph(llm: LLM, tools: Toolbox, mode: str = "planned", max_iterations: int = 2):
    assert mode in ("react", "planned")
    catalog: list[dict] = []

    def bump(s: State, node: str, llm_used: int = 0) -> dict:
        return {"steps": s["steps"] + 1, "llm_calls": s["llm_calls"] + llm_used, "trace": s["trace"] + [node]}

    async def run_step(s: State, evidence: list[dict]) -> list[dict]:
        step = s["plan"][len(evidence)]
        try:
            args = _resolve(step["args"], evidence)
            result = await tools.call(step["tool"], args)
            return evidence + [{"tool": step["tool"], "args": args, "ok": True, "result": result}]
        except (ToolError, KeyError, IndexError, ValueError) as e:
            return evidence + [{"tool": step["tool"], "args": step["args"], "ok": False, "error": str(e)}]

    @traced_node("planner", mode)
    async def planner(s: State) -> dict:
        if s["plan"] and s["cursor"] < len(s["plan"]):  # ReAct re-entry: decide next action
            return bump(s, "planner", llm_used=1)
        if not catalog:
            catalog.extend(await tools.list_tools())
        out = await llm.plan(s["task"], catalog, s["feedback"], s["history"])
        steps = [x for x in out.get("steps", []) if x.get("tool") in TOOL_KIND][:5]
        return {**bump(s, "planner", llm_used=1), "task_type": out.get("task_type", "kb_answer"),
                "refuse": bool(out.get("refuse")), "plan": steps, "cursor": 0, "evidence": []}

    @traced_node("retriever", mode)
    async def retriever(s: State) -> dict:
        ev, cur = list(s["evidence"]), s["cursor"]
        while cur < len(s["plan"]) and TOOL_KIND[s["plan"][cur]["tool"]] == "retrieve":
            ev = await run_step(s, ev)
            cur += 1
            if mode == "react":
                break
        return {**bump(s, "retriever"), "evidence": ev, "cursor": cur}

    @traced_node("executor", mode)
    async def executor(s: State) -> dict:
        ev, cur = list(s["evidence"]), s["cursor"]
        while cur < len(s["plan"]):
            ev = await run_step(s, ev)
            cur += 1
            if mode == "react":
                break
        update: dict = {"evidence": ev, "cursor": cur}
        used = 0
        if cur >= len(s["plan"]):  # all tools done -> draft the answer
            update["draft"] = await llm.draft(s["task"], s.get("task_type", ""), ev)
            used = 1
        return {**bump(s, "executor", llm_used=used), **update}

    @traced_node("reviewer", mode)
    async def reviewer(s: State) -> dict:
        errs = [e for e in s["evidence"] if not e["ok"]]
        deterministic_ok = bool(s["draft"].strip()) and not errs and (s["refuse"] or bool(s["evidence"]))
        if mode == "planned" and deterministic_ok:
            verdict, used = {"ok": True, "feedback": ""}, 0  # skip LLM self-reflection
        else:
            verdict, used = await llm.review(s["task"], s["evidence"], s["draft"]), 1
        base = bump(s, "reviewer", llm_used=used)
        if verdict.get("ok") or s["iteration"] >= max_iterations:
            return {**base, "review": verdict, "answer": s["draft"]}
        return {**base, "review": verdict, "feedback": verdict.get("feedback", ""),
                "iteration": s["iteration"] + 1, "history": s["history"] + s["evidence"],
                "plan": [], "cursor": 0, "evidence": []}

    @traced_router("planner")
    def after_planner(s: State) -> str:
        pending = s["plan"][s["cursor"]:]
        return "retriever" if pending and TOOL_KIND[pending[0]["tool"]] == "retrieve" else "executor"

    @traced_router("retriever")
    def after_retriever(s: State) -> str:
        return "planner" if mode == "react" and s["cursor"] < len(s["plan"]) else "executor"

    @traced_router("executor")
    def after_executor(s: State) -> str:
        return "planner" if s["cursor"] < len(s["plan"]) else "reviewer"

    @traced_router("reviewer")
    def after_reviewer(s: State) -> str:
        return END if s.get("answer") else "planner"

    g = StateGraph(State)
    for name, fn in [("planner", planner), ("retriever", retriever), ("executor", executor), ("reviewer", reviewer)]:
        g.add_node(name, fn)
    g.add_edge(START, "planner")
    g.add_conditional_edges("planner", after_planner, ["retriever", "executor"])
    g.add_conditional_edges("retriever", after_retriever, ["planner", "executor"])
    g.add_conditional_edges("executor", after_executor, ["planner", "reviewer"])
    g.add_conditional_edges("reviewer", after_reviewer, ["planner", END])
    return g.compile()


async def run_task(task: str, llm: LLM, tools: Toolbox, mode: str = "planned") -> dict:
    graph = build_graph(llm, tools, mode)
    t0 = time.perf_counter()
    final = await graph.ainvoke(initial_state(task), {"recursion_limit": 60})
    final["latency_ms"] = (time.perf_counter() - t0) * 1000
    final["tools_called"] = [e["tool"] for e in final["evidence"]] + [e["tool"] for e in final["history"]]
    return final
