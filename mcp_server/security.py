"""Auth, rate limiting, and SQL safety for the MCP server."""
from __future__ import annotations

import functools
import hmac
import os
import re
import threading
import time


class RateLimitError(RuntimeError):
    pass


class SQLSafetyError(ValueError):
    pass


class TokenBucket:
    def __init__(self, capacity: float, refill_per_sec: float):
        self.capacity, self.refill = capacity, refill_per_sec
        self.tokens, self.ts = capacity, time.monotonic()
        self.lock = threading.Lock()

    def acquire(self) -> None:
        with self.lock:
            now = time.monotonic()
            self.tokens = min(self.capacity, self.tokens + (now - self.ts) * self.refill)
            self.ts = now
            if self.tokens < 1:
                raise RateLimitError("rate_limited: too many tool calls, retry shortly")
            self.tokens -= 1


limiter = TokenBucket(
    capacity=float(os.getenv("RATE_LIMIT_BURST", "30")),
    refill_per_sec=float(os.getenv("RATE_LIMIT_PER_SEC", "10")),
)


def rate_limited(fn):
    @functools.wraps(fn)
    def wrapper(*a, **k):
        limiter.acquire()
        return fn(*a, **k)
    return wrapper


class BearerAuthMiddleware:
    """ASGI middleware for the HTTP transport. /healthz stays open for Cloud Run probes."""

    def __init__(self, app, token: str):
        if not token:
            raise RuntimeError("MCP_API_KEY must be set for the HTTP transport")
        self.app, self.token = app, token.encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] != "/healthz":
            headers = dict(scope["headers"])
            supplied = headers.get(b"authorization", b"").removeprefix(b"Bearer ").strip()
            if not hmac.compare_digest(supplied, self.token):
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"application/json")]})
                await send({"type": "http.response.body", "body": b'{"error":"unauthorized"}'})
                return
        if scope["type"] == "http" and scope["path"] == "/healthz":
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})
            return
        await self.app(scope, receive, send)


_DENY = re.compile(
    r"\b(insert|update|delete|drop|alter|create|attach|detach|pragma|replace|vacuum|reindex|truncate)\b", re.I)
_START = re.compile(r"^\s*(select|with)\b", re.I)

# sqlite authorizer action codes we allow: READ, SELECT, FUNCTION, RECURSIVE
ALLOWED_ACTIONS = {20, 21, 31, 33}


def validate_sql(sql: str) -> str:
    sql = sql.strip().rstrip(";").strip()
    if not sql:
        raise SQLSafetyError("empty query")
    if ";" in sql:
        raise SQLSafetyError("multiple statements are not allowed")
    if not _START.match(sql):
        raise SQLSafetyError("only SELECT queries are allowed")
    if _DENY.search(sql):
        raise SQLSafetyError("query contains a forbidden keyword (read-only access)")
    return sql


def authorizer(action, *_):
    import sqlite3
    return sqlite3.SQLITE_OK if action in ALLOWED_ACTIONS else sqlite3.SQLITE_DENY
