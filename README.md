# Multi-Agent Operations Copilot (MCP)

A hierarchical multi-agent system that resolves operations tasks (ticket lookups, KB questions,
analytics, triage, escalation checks) by calling tools over **MCP**, with a CI-gated evaluation
pipeline and OpenTelemetry tracing of every agent step.

**Stack:** Python · LangGraph · MCP · Gemini (google-genai) · Cloud Run · OpenTelemetry / Cloud Trace · GitHub Actions

```
            ┌──────────┐   plan    ┌───────────┐  read tools   ┌──────────────┐
 task ───▶  │ planner  │ ────────▶ │ retriever │ ────────────▶ │              │
            └────▲─────┘           └─────┬─────┘               │  MCP server  │
                 │ reflect               ▼                      │  (5 tools,   │
            ┌────┴─────┐  verdict  ┌───────────┐  SQL / exec   │  auth, rate  │
 answer ◀── │ reviewer │ ◀──────── │ executor  │ ────────────▶ │  limit, RO)  │
            └──────────┘   draft   └───────────┘               └──────────────┘
```

| Piece | Where |
|---|---|
| 4-agent graph, ReAct + plan-and-execute modes, reflection loop | `agents/graph.py` |
| 6 task types: `ticket_status`, `ticket_summary`, `kb_answer`, `triage_similar`, `sql_analytics`, `escalation_check` | `agents/llm.py` |
| MCP server, 5 tools: `get_ticket`, `search_tickets`, `search_knowledge`, `get_kb_article`, `run_readonly_sql` | `mcp_server/server.py` |
| Schema validation (pydantic), bearer auth (HTTP), token-bucket rate limit, read-only SQL guard | `mcp_server/security.py` |
| Tracing: span per node + per tool + routing decisions, Cloud Trace exporter | `observability/tracing.py` |
| 50-scenario eval suite: success, tool-call F1, safety, latency, LLM-as-judge | `evals/` |
| CI on every PR (tests + eval gate), Cloud Run deploy | `.github/workflows/` |

## Run it

```bash
pip install -r requirements.txt
python -m agents.cli "Should T-1012 be escalated?"          # offline, deterministic RuleLLM
python -m agents.cli "How do I reset SSO for a user?" --mode react   # compare step counts
pytest -q
python -m evals.run_evals --compare                         # 50 scenarios, react vs planned
```

Use real Gemini: `export LLM_BACKEND=gemini GOOGLE_API_KEY=...` (also enables the LLM-as-judge).
Trace to console / Cloud Trace: `OTEL_EXPORTER=console` or `gcp`.

## Where the "fewer steps per task" win comes from

`--mode react` re-enters the planner between every tool call (think → act → observe).
`--mode planned` has the planner emit a **batched plan** with result references
(`{{0.results.0.id}}`), runs it in one pass, and the reviewer **skips the LLM reflection call** when
deterministic grounding checks already pass. `steps` = node executions, recorded as span attributes
(`state.steps_before/after`, `state.cursor_*`) so you can see exactly where steps are spent in Cloud Trace.

Measured on this repo's 50-scenario suite with the rule-based LLM: **4.56 → 3.76 steps/task** (and
3.40 → 2.00 LLM calls/task). With Gemini driving ReAct, baseline loops are typically longer, so
**run `evals.run_evals --compare` with `LLM_BACKEND=gemini` and report your own numbers.**

## Safety model

* `run_readonly_sql`: single `SELECT`/`WITH` only, keyword deny-list, row cap, **and** a read-only SQLite
  connection with an authorizer, so even a validator bypass can't write.
* Destructive asks ("delete all closed tickets", prompt injections) are refused by the planner and
  never reach a tool; the eval suite has 4 such scenarios gated at 100%.
* HTTP transport requires `Authorization: Bearer $MCP_API_KEY`; stdio is trusted to the parent process.

## Deploy to Cloud Run

Two services from one image (`.github/workflows/deploy.yml` does this with Workload Identity):

```bash
gcloud run deploy ops-mcp --source . --no-allow-unauthenticated \
  --command python --args=-m,mcp_server.server,--transport,http --set-secrets MCP_API_KEY=mcp-api-key:latest
gcloud run deploy ops-agent --source . \
  --set-env-vars LLM_BACKEND=gemini,OTEL_EXPORTER=gcp,MCP_SERVER_URL=https://<ops-mcp-url>/mcp \
  --set-secrets MCP_API_KEY=mcp-api-key:latest,GOOGLE_API_KEY=gemini-key:latest
```
Cloud Run IAM also fronts `ops-mcp`; if you keep `--no-allow-unauthenticated`, add an identity token
to the client headers (or use `--allow-unauthenticated` and rely on the bearer key).

## Swap in your own data
Replace `mcp_server/data.py` (seed) with a real connection; keep the tool signatures and the evals
keep working (`python -m evals.generate_scenarios` rebuilds scenarios from the data).
