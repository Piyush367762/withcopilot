import argparse
import asyncio
import json

from observability.tracing import setup_tracing

from .graph import run_task
from .llm import get_llm
from .mcp_client import Toolbox


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("task")
    ap.add_argument("--mode", choices=["planned", "react"], default="planned")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    setup_tracing()
    async with Toolbox() as tb:
        out = await run_task(a.task, get_llm(), tb, a.mode)
    if a.json:
        print(json.dumps({k: out[k] for k in ("answer", "task_type", "steps", "llm_calls", "trace", "latency_ms")}, indent=2))
    else:
        print(out["answer"])
        print(f"\n[{out['task_type']}] steps={out['steps']} llm_calls={out['llm_calls']} path={' > '.join(out['trace'])}")


if __name__ == "__main__":
    asyncio.run(main())
