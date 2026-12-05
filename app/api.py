"""HTTP front door for the agent (deploy to Cloud Run). POST /run {"task": "..."}"""
import os

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from agents.graph import run_task
from agents.llm import get_llm
from agents.mcp_client import Toolbox
from observability.tracing import setup_tracing

setup_tracing("ops-copilot-api")
app = FastAPI(title="Ops Copilot")


class RunRequest(BaseModel):
    task: str = Field(min_length=3, max_length=1000)
    mode: str = "planned"


@app.get("/healthz")
def health():
    return {"ok": True}


@app.post("/run")
async def run(req: RunRequest, authorization: str = Header(default="")):
    key = os.getenv("API_KEY")
    if key and authorization != f"Bearer {key}":
        raise HTTPException(401, "unauthorized")
    async with Toolbox() as tb:  # MCP_SERVER_URL set => remote MCP server, else local stdio subprocess
        out = await run_task(req.task, get_llm(), tb, req.mode)
    return {k: out[k] for k in ("answer", "task_type", "steps", "llm_calls", "trace", "latency_ms")}
