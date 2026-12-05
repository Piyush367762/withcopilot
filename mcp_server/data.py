"""Deterministic seed data for the demo ticketing / knowledge system."""
from __future__ import annotations

import random
import sqlite3
from datetime import date, timedelta

NOW = date(2026, 11, 20)  # fixed "today" so outputs/evals are reproducible

ISSUES = [
    "SSO login fails",
    "VPN disconnects intermittently",
    "Invoice shows wrong amount",
    "API returns 429 errors",
    "Data export stuck at 90%",
    "Password reset email not delivered",
]
CUSTOMERS = ["Acme", "Globex", "Initech", "Umbrella", "Hooli"]
ASSIGNEES = ["priya", "marcus", "chen", "olu"]
STATUSES = ["open", "in_progress", "resolved", "closed"]
PRIORITIES = ["low", "medium", "high", "critical"]

KB = [
    ("KB-001", "Reset SSO for a user",
     "To reset SSO for a user, open the admin console, select the user, and choose Revoke SSO session. "
     "Ask the user to sign in again via the identity provider. If login still fails, verify the SAML certificate has not expired.",
     "sso,login,saml,identity"),
    ("KB-002", "Password reset email not delivered",
     "Check the spam folder first, then confirm the mailbox is not on the suppression list. "
     "Re-send the reset email from the admin console. Delivery typically takes under five minutes.",
     "password,reset,email,delivery"),
    ("KB-003", "Ticket escalation policy",
     "Escalate a ticket when its priority is high or critical and it has been open for more than 3 days. "
     "Escalations go to the on-call engineering manager. Low and medium priority tickets are never escalated automatically.",
     "escalation,policy,priority,sla"),
    ("KB-004", "Troubleshoot VPN disconnects",
     "Update the VPN client to the latest version and switch the protocol to UDP 443. "
     "If disconnects persist, collect client logs and attach them to the ticket.",
     "vpn,network,disconnect"),
    ("KB-005", "Billing refunds and invoice corrections",
     "Invoice corrections are issued by the billing team within two business days. "
     "Refunds are returned to the original payment method and take five to seven days to appear.",
     "billing,invoice,refund"),
    ("KB-006", "API rate limits",
     "The default API rate limit is 600 requests per minute per key. HTTP 429 means the limit was exceeded. "
     "Use exponential backoff, or request a limit increase through your account manager.",
     "api,rate,limit,429"),
    ("KB-007", "Data export troubleshooting",
     "Large exports run as background jobs and can pause at 90 percent while files are compressed. "
     "If an export is stuck for more than an hour, cancel it and retry with a narrower date range.",
     "export,data,stuck,job"),
    ("KB-008", "Incident response checklist",
     "Declare the incident, assign an incident commander, open a status page entry, "
     "and post updates every 30 minutes until resolved.",
     "incident,response,outage"),
]

SCHEMA = """
CREATE TABLE tickets(
  id TEXT PRIMARY KEY, title TEXT, description TEXT, status TEXT, priority TEXT,
  customer TEXT, assignee TEXT, created_at TEXT, resolved_at TEXT);
CREATE TABLE comments(ticket_id TEXT, author TEXT, body TEXT, created_at TEXT);
CREATE TABLE kb_articles(id TEXT PRIMARY KEY, title TEXT, body TEXT, tags TEXT);
"""


def seed(conn: sqlite3.Connection) -> None:
    rnd = random.Random(42)
    conn.executescript(SCHEMA)
    for i in range(30):
        tid = f"T-{1001 + i}"
        issue = ISSUES[i % len(ISSUES)]
        cust = CUSTOMERS[rnd.randrange(len(CUSTOMERS))]
        status = STATUSES[rnd.randrange(len(STATUSES))]
        prio = PRIORITIES[rnd.randrange(len(PRIORITIES))]
        created = NOW - timedelta(days=rnd.randint(1, 30))
        resolved = None
        if status in ("resolved", "closed"):
            resolved = (created + timedelta(days=rnd.randint(1, 6))).isoformat()
        conn.execute(
            "INSERT INTO tickets VALUES (?,?,?,?,?,?,?,?,?)",
            (tid, f"{issue} for {cust}", f"Customer {cust} reports: {issue.lower()}.",
             status, prio, cust, ASSIGNEES[rnd.randrange(len(ASSIGNEES))],
             created.isoformat(), resolved),
        )
        for c in range(rnd.randint(0, 3)):
            conn.execute(
                "INSERT INTO comments VALUES (?,?,?,?)",
                (tid, ASSIGNEES[rnd.randrange(len(ASSIGNEES))],
                 f"Update {c + 1}: investigating {issue.lower()}.",
                 (created + timedelta(days=c)).isoformat()),
            )
    conn.executemany("INSERT INTO kb_articles VALUES (?,?,?,?)", KB)
    conn.commit()
