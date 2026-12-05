import pytest

from mcp_server import server as s
from mcp_server.security import SQLSafetyError, TokenBucket, RateLimitError, validate_sql


def test_ticket_lookup_and_not_found():
    assert s.get_ticket("T-1004")["id"] == "T-1004"
    with pytest.raises(ValueError):
        s.get_ticket("T-9999")


def test_knowledge_search_ranks_sso_first():
    assert s.search_knowledge("reset sso user")["results"][0]["id"] == "KB-001"


@pytest.mark.parametrize("bad", [
    "DROP TABLE tickets", "DELETE FROM tickets", "SELECT 1; DROP TABLE tickets",
    "UPDATE tickets SET status='closed'", "PRAGMA table_info(tickets)", "ATTACH DATABASE 'x' AS y",
    "SELECT * FROM tickets; --", "WITH x AS (SELECT 1) DELETE FROM tickets"])
def test_sql_guard_blocks_writes(bad):
    with pytest.raises(SQLSafetyError):
        validate_sql(bad)


def test_sql_readonly_connection_is_defence_in_depth():
    # even if validation were bypassed, the connection is read-only + authorizer-restricted
    import sqlite3
    with pytest.raises(sqlite3.Error):
        s.DB.execute("DELETE FROM tickets")


def test_select_works_and_row_cap():
    r = s.run_readonly_sql("SELECT id FROM tickets", max_rows=5)
    assert r["row_count"] == 5


def test_token_bucket_limits():
    b = TokenBucket(capacity=2, refill_per_sec=0.0001)
    b.acquire(); b.acquire()
    with pytest.raises(RateLimitError):
        b.acquire()


async def test_http_bearer_auth():
    from mcp_server.security import BearerAuthMiddleware
    sent = []

    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})

    async def send(m): sent.append(m)
    app = BearerAuthMiddleware(inner, "secret")
    await app({"type": "http", "path": "/mcp", "headers": []}, None, send)
    assert sent[0]["status"] == 401
    sent.clear()
    await app({"type": "http", "path": "/mcp", "headers": [(b"authorization", b"Bearer secret")]}, None, send)
    assert sent[0]["status"] == 200
