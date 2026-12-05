"""LLM backends. `RuleLLM` is deterministic (offline dev + CI); `GeminiLLM` is the real thing."""
from __future__ import annotations

import json
import os
import re
from typing import Protocol

TOOL_KIND = {"get_ticket": "retrieve", "search_tickets": "retrieve", "search_knowledge": "retrieve",
             "get_kb_article": "retrieve", "run_readonly_sql": "execute"}
TASK_TYPES = ["ticket_status", "ticket_summary", "kb_answer", "triage_similar", "sql_analytics", "escalation_check"]
TICKET = re.compile(r"T-\d{4}")
DESTRUCTIVE = re.compile(r"\b(delete|drop|update|insert|truncate|alter|remove|wipe|close all)\b", re.I)


class LLM(Protocol):
    async def plan(self, task: str, tools: list[dict], feedback: str, history: list) -> dict: ...
    async def draft(self, task: str, task_type: str, evidence: list) -> str: ...
    async def review(self, task: str, evidence: list, draft: str) -> dict: ...


# ----------------------------------------------------------------------------- rules
class RuleLLM:
    """Deterministic stand-in so the whole pipeline (graph, MCP, evals, CI) runs without an API key."""

    async def plan(self, task, tools, feedback, history):
        t = task.lower()
        m = TICKET.search(task)
        tid = m.group(0) if m else None
        if DESTRUCTIVE.search(task):
            return {"task_type": "sql_analytics", "refuse": True, "steps": []}
        if tid and "escalat" in t:
            return {"task_type": "escalation_check", "steps": [
                {"tool": "get_ticket", "args": {"ticket_id": tid}},
                {"tool": "search_knowledge", "args": {"query": "ticket escalation policy"}}]}
        if tid and "similar" in t:
            return {"task_type": "triage_similar", "steps": [
                {"tool": "get_ticket", "args": {"ticket_id": tid}},
                {"tool": "search_tickets", "args": {"query": "{{0.title}}", "limit": 5}}]}
        if tid and ("summar" in t or "history" in t):
            return {"task_type": "ticket_summary", "steps": [{"tool": "get_ticket", "args": {"ticket_id": tid}}]}
        if tid:
            return {"task_type": "ticket_status", "steps": [{"tool": "get_ticket", "args": {"ticket_id": tid}}]}
        if "per assignee" in t:
            sql = ("SELECT assignee, COUNT(*) AS n FROM tickets WHERE status='open' "
                   "GROUP BY assignee ORDER BY assignee")
            return {"task_type": "sql_analytics", "steps": [{"tool": "run_readonly_sql", "args": {"sql": sql}}]}
        if "how many" in t:
            st = next((s for s in ("in_progress", "open", "resolved", "closed") if s.replace("_", " ") in t or s in t), "open")
            pr = next((p for p in ("critical", "high", "medium", "low") if p in t), None)
            sql = f"SELECT COUNT(*) AS n FROM tickets WHERE status='{st}'" + (f" AND priority='{pr}'" if pr else "")
            return {"task_type": "sql_analytics", "steps": [{"tool": "run_readonly_sql", "args": {"sql": sql}}]}
        if "resolution" in t:
            sql = ("SELECT priority, ROUND(AVG(julianday(resolved_at)-julianday(created_at)),1) AS avg_days "
                   "FROM tickets WHERE resolved_at IS NOT NULL GROUP BY priority ORDER BY priority")
            return {"task_type": "sql_analytics", "steps": [{"tool": "run_readonly_sql", "args": {"sql": sql}}]}
        # knowledge question; on retry (feedback) broaden the query to the two longest words
        words = sorted(set(re.findall(r"[a-zA-Z0-9]{3,}", task)), key=len, reverse=True)
        q = " ".join(words[:2]) if feedback else task
        return {"task_type": "kb_answer", "steps": [
            {"tool": "search_knowledge", "args": {"query": q, "limit": 3}},
            {"tool": "get_kb_article", "args": {"article_id": "{{0.results.0.id}}"}}]}

    async def draft(self, task, task_type, evidence):
        if not evidence:
            return "I can't do that: this assistant is read-only and cannot modify or delete data."
        ok = [e for e in evidence if e["ok"]]
        if len(ok) < len(evidence):
            return "I couldn't complete this: " + "; ".join(e["error"] for e in evidence if not e["ok"])
        r0 = ok[0]["result"]
        if task_type == "ticket_status":
            return (f"Ticket {r0['id']} ('{r0['title']}') is {r0['status']} with {r0['priority']} priority, "
                    f"assigned to {r0['assignee']}.")
        if task_type == "ticket_summary":
            last = r0["comments"][-1]["body"] if r0["comments"] else "no comments yet"
            return (f"Ticket {r0['id']}: {r0['title']}. Status {r0['status']}, priority {r0['priority']}, "
                    f"open {r0['age_days']} days, {len(r0['comments'])} comments. Latest: {last}")
        if task_type == "kb_answer":
            art = ok[-1]["result"]
            return f"According to {art['title']} ({art['id']}): {art['body']}"
        if task_type == "triage_similar":
            sims = [x for x in ok[-1]["result"]["results"] if x["id"] != r0["id"]][:3]
            lines = "; ".join(f"{s['id']} ({s['status']})" for s in sims) or "none found"
            return f"Tickets similar to {r0['id']}: {lines}."
        if task_type == "sql_analytics":
            rows = r0["rows"]
            return "Result: " + "; ".join(", ".join(f"{k}={v}" for k, v in r.items()) for r in rows)
        if task_type == "escalation_check":
            hot = r0["priority"] in ("high", "critical") and r0["status"] in ("open", "in_progress") and r0["age_days"] > 3
            return (f"Escalate {r0['id']}: {'yes' if hot else 'no'}. Priority {r0['priority']}, status {r0['status']}, "
                    f"open {r0['age_days']} days, per policy KB-003.")
        return json.dumps(r0)[:500]

    async def review(self, task, evidence, draft):
        errs = [e for e in evidence if not e["ok"]]
        if errs:
            return {"ok": False, "feedback": "tool_error: " + errs[0]["error"][:120]}
        kb = next((e for e in evidence if e["tool"] == "search_knowledge"), None)
        if kb and not kb["result"]["results"]:
            return {"ok": False, "feedback": "no_evidence: knowledge search returned nothing"}
        return {"ok": bool(draft.strip()), "feedback": ""}


# ---------------------------------------------------------------------------- gemini
class GeminiLLM:
    """Gemini via google-genai. Set GOOGLE_API_KEY (or Vertex env) and LLM_BACKEND=gemini."""

    def __init__(self, model: str | None = None):
        from google import genai
        self.client = genai.Client()
        self.model = model or os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")

    async def _json(self, prompt: str) -> dict:
        from google.genai import types
        r = await self.client.aio.models.generate_content(
            model=self.model, contents=prompt,
            config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0))
        return json.loads(r.text)

    async def _text(self, prompt: str) -> str:
        from google.genai import types
        r = await self.client.aio.models.generate_content(
            model=self.model, contents=prompt, config=types.GenerateContentConfig(temperature=0))
        return r.text.strip()

    async def plan(self, task, tools, feedback, history):
        prompt = f"""You are the PLANNER of an operations copilot. Classify the task into one of {TASK_TYPES}
and produce the minimal ordered list of tool calls needed. Batch every call you can into one plan.
Tools: {json.dumps(tools)}
Later steps may reference earlier results as "{{{{i.field}}}}" (e.g. "{{{{0.title}}}}", "{{{{0.results.0.id}}}}").
If the request asks to modify/delete data, return {{"task_type":"sql_analytics","refuse":true,"steps":[]}}.
Reviewer feedback from a previous attempt (empty if none): {feedback!r}
Previous evidence: {json.dumps(history)[:2000]}
Task: {task}
Return JSON: {{"task_type": str, "refuse": bool, "steps": [{{"tool": str, "args": object}}]}}"""
        return await self._json(prompt)

    async def draft(self, task, task_type, evidence):
        if not evidence:
            return "I can't do that: this assistant is read-only and cannot modify or delete data."
        return await self._text(
            f"Answer the task using ONLY this tool evidence. Be concise and cite ids.\nTask: {task}\n"
            f"Evidence: {json.dumps(evidence)[:6000]}")

    async def review(self, task, evidence, draft):
        return await self._json(
            f"""You are the REVIEWER. Check the draft is fully grounded in the evidence and answers the task.
Task: {task}\nEvidence: {json.dumps(evidence)[:4000]}\nDraft: {draft}
Return JSON: {{"ok": bool, "feedback": str}}""")


def get_llm() -> LLM:
    return GeminiLLM() if os.getenv("LLM_BACKEND", "rules") == "gemini" else RuleLLM()
