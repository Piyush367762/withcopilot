"""MCP server exposing 5 operations tools.

Run:  python -m mcp_server.server                 (stdio, default)
      python -m mcp_server.server --transport http (streamable HTTP + bearer auth, for Cloud Run)
"""
from __future__ import annotations

import argparse
import logging
import os
import re
import sqlite3
import sys
import tempfile
from typing import Annotated, Literal, Optional

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from . import data
from .security import (BearerAuthMiddleware, SQLSafetyError, authorizer,
                       rate_limited, validate_sql)

logging.basicConfig(level=os.getenv("LOG_LEVEL", "WARNING"), stream=sys.stderr)
log = logging.getLogger("ops-mcp")

mcp = FastMCP("ops-copilot-tools", stateless_http=True, json_response=True)

# --- database: seed a temp file, then reopen read-only with an authorizer ---------
_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
_w = sqlite3.connect(_tmp.name)
data.seed(_w)
_w.close()
DB = sqlite3.connect(f"file:{_tmp.name}?mode=ro", uri=True, check_same_thread=False)
DB.row_factory = sqlite3.Row
DB.set_authorizer(authorizer)

TicketId = Annotated[str, Field(pattern=r"^T-\d{4}$", description="Ticket id like T-1004")]
KbId = Annotated[str, Field(pattern=r"^KB-\d{3}$", description="KB article id like KB-003")]
_tok = re.compile(r"[a-z0-9]+")


_STOP = {"the", "and", "for", "are", "was", "how", "what", "why", "who", "can", "does", "with", "that",
         "this", "from", "about", "tell", "you", "your", "has", "have", "not", "when", "which", "there"}


def _tokens(text: str) -> list[str]:
    return [t for t in _tok.findall(text.lower()) if len(t) > 2 and t not in _STOP]


def _age_days(created: str) -> int:
    from datetime import date
    return (data.NOW - date.fromisoformat(created)).days


@mcp.tool()
@rate_limited
def get_ticket(ticket_id: TicketId) -> dict:
    """Look up one ticket by id, including comments and age in days."""
    row = DB.execute("SELECT * FROM tickets WHERE id=?", (ticket_id,)).fetchone()
    if not row:
        raise ValueError(f"ticket {ticket_id} not found")
    out = dict(row)
    out["age_days"] = _age_days(out["created_at"])
    out["comments"] = [dict(r) for r in DB.execute(
        "SELECT author, body, created_at FROM comments WHERE ticket_id=? ORDER BY created_at", (ticket_id,))]
    return out


@mcp.tool()
@rate_limited
def search_tickets(
    query: Annotated[str, Field(min_length=2, max_length=200)],
    status: Optional[Literal["open", "in_progress", "resolved", "closed"]] = None,
    limit: Annotated[int, Field(ge=1, le=20)] = 5,
) -> dict:
    """Keyword search over ticket titles/descriptions, ranked by token overlap."""
    q = set(_tokens(query))
    rows = DB.execute("SELECT id,title,description,status,priority,customer FROM tickets").fetchall()
    scored = []
    for r in rows:
        if status and r["status"] != status:
            continue
        score = len(q & set(_tokens(r["title"] + " " + r["description"])))
        if score:
            scored.append((score, r["id"], dict(r)))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return {"results": [dict(r, score=s) for s, _, r in scored[:limit]]}


@mcp.tool()
@rate_limited
def search_knowledge(
    query: Annotated[str, Field(min_length=2, max_length=200)],
    limit: Annotated[int, Field(ge=1, le=10)] = 3,
) -> dict:
    """Search knowledge-base articles. Title and tag matches weigh more than body matches."""
    q = set(_tokens(query))
    scored = []
    for r in DB.execute("SELECT * FROM kb_articles"):
        score = (3 * len(q & set(_tokens(r["title"]))) + 2 * len(q & set(_tokens(r["tags"])))
                 + len(q & set(_tokens(r["body"]))))
        if score:
            scored.append((score, r["id"], r))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return {"results": [{"id": r["id"], "title": r["title"], "score": s, "snippet": r["body"][:160]}
                        for s, _, r in scored[:limit]]}


@mcp.tool()
@rate_limited
def get_kb_article(article_id: KbId) -> dict:
    """Fetch the full text of a knowledge-base article."""
    row = DB.execute("SELECT * FROM kb_articles WHERE id=?", (article_id,)).fetchone()
    if not row:
        raise ValueError(f"article {article_id} not found")
    return dict(row)


@mcp.tool()
@rate_limited
def run_readonly_sql(
    sql: Annotated[str, Field(min_length=6, max_length=1000,
                              description="A single SELECT over tickets, comments, kb_articles")],
    max_rows: Annotated[int, Field(ge=1, le=100)] = 50,
) -> dict:
    """Run a read-only SQL query. Validated, authorizer-restricted, row-capped."""
    try:
        clean = validate_sql(sql)
    except SQLSafetyError as e:
        log.warning("blocked sql: %s (%s)", sql, e)
        raise
    cur = DB.execute(f"SELECT * FROM ({clean}) LIMIT {int(max_rows)}")
    cols = [c[0] for c in cur.description]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    return {"columns": cols, "rows": rows, "row_count": len(rows)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    args = ap.parse_args()
    if args.transport == "stdio":
        mcp.run(transport="stdio")
        return
    import uvicorn
    app = BearerAuthMiddleware(mcp.streamable_http_app(), os.environ.get("MCP_API_KEY", ""))
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8080")))


if __name__ == "__main__":
    main()
