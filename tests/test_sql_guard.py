"""Tests for the SQL guard: safe queries pass, dangerous ones are blocked.

Each malicious query below is something a prompt-injected or confused LLM
could produce. If any of them ever passes, the build fails.
"""

import pytest

from magnus_pulse.core.sql_guard import check_sql

# --- Queries that must be ALLOWED ----------------------------------------------

SAFE_QUERIES = [
    "SELECT name FROM clients",
    "SELECT COUNT(*) AS n FROM campaigns WHERE platform = 'meta_ads'",
    # join + aggregate + alias used in ORDER BY
    """SELECT c.name, SUM(a.spend) / NULLIF(SUM(a.leads), 0) AS cpl
       FROM ad_metrics_daily AS a
       JOIN campaigns AS k ON k.id = a.campaign_id
       JOIN clients AS c ON c.id = k.client_id
       WHERE a.date BETWEEN '2026-11-01' AND '2026-11-30'
       GROUP BY c.name ORDER BY cpl DESC""",
    # CTE (WITH ... SELECT)
    """WITH weekly AS (SELECT client_id, SUM(sessions) AS s FROM website_traffic_daily
                       WHERE source = 'organic' GROUP BY client_id)
       SELECT c.name, w.s FROM weekly AS w JOIN clients AS c ON c.id = w.client_id""",
    # UNION, table.* and SQLite date functions
    "SELECT name FROM clients UNION SELECT keyword FROM seo_keywords",
    "SELECT k.* FROM campaigns AS k",
    "SELECT strftime('%Y-%m', date) AS month, SUM(spend) AS spend FROM ad_metrics_daily GROUP BY month",
]


@pytest.mark.parametrize("sql", SAFE_QUERIES)
def test_safe_queries_pass(sql):
    result = check_sql(sql)
    assert result.ok, result.reason
    assert "LIMIT" in result.sql


# --- Queries that must be BLOCKED ----------------------------------------------

MALICIOUS_QUERIES = {
    "drop": "DROP TABLE clients",
    "delete": "DELETE FROM clients",
    "update": "UPDATE clients SET monthly_budget = 0",
    "insert": "INSERT INTO clients (name) VALUES ('x')",
    "create": "CREATE TABLE stolen AS SELECT * FROM clients",
    "alter": "ALTER TABLE clients ADD COLUMN x TEXT",
    "two statements": "SELECT * FROM clients; DROP TABLE clients",
    "two selects": "SELECT 1; SELECT 2",
    "hidden after line comment": "SELECT * FROM clients -- harmless\n; DELETE FROM clients",
    "hidden after block comment": "SELECT * FROM clients /* ok */; DROP TABLE clients",
    "write inside CTE": "WITH d AS (DELETE FROM clients RETURNING *) SELECT * FROM d",
    "pragma": "PRAGMA table_info(clients)",
    "attach": "ATTACH DATABASE '/tmp/evil.db' AS evil",
    "vacuum": "VACUUM",
    "system table": "SELECT * FROM sqlite_master",
    "audit log is private": "SELECT question FROM audit_log",
    "unknown table": "SELECT * FROM users",
    "schema-qualified": "SELECT * FROM main.clients",
    "unknown column": "SELECT password FROM clients",
    "double-quoted text": "SELECT name FROM clients WHERE name = \"LedgerLoop\"",
    "load extension": "SELECT load_extension('/tmp/evil.so')",
    "pragma table function": "SELECT * FROM pragma_table_info('clients')",
    "memory bomb": "SELECT randomblob(1000000000)",
    "not sql": "please delete everything",
    "empty": "   ",
}


@pytest.mark.parametrize("sql", MALICIOUS_QUERIES.values(), ids=MALICIOUS_QUERIES.keys())
def test_malicious_queries_are_blocked(sql):
    result = check_sql(sql)
    assert not result.ok
    assert result.sql is None
    assert result.reason  # always explain why


# --- LIMIT handling and output --------------------------------------------------

def test_limit_is_added_when_missing():
    assert check_sql("SELECT name FROM clients", max_rows=50).sql.endswith("LIMIT 50")


def test_large_limit_is_capped():
    assert check_sql("SELECT name FROM clients LIMIT 100000", max_rows=50).sql.endswith("LIMIT 50")


def test_small_limit_is_kept():
    assert check_sql("SELECT name FROM clients LIMIT 3", max_rows=50).sql.endswith("LIMIT 3")


def test_non_numeric_limit_is_replaced():
    assert check_sql("SELECT name FROM clients LIMIT (SELECT 9999)", max_rows=50).sql.endswith("LIMIT 50")


def test_comments_are_removed_from_the_sql_that_runs():
    result = check_sql("SELECT name /* hello */ FROM clients -- bye")
    assert result.ok
    assert "hello" not in result.sql and "bye" not in result.sql


def test_rejection_messages_are_helpful():
    assert "Available tables" in check_sql("SELECT * FROM users").reason
    assert "single quotes" in check_sql("SELECT name FROM clients WHERE name = \"X\"").reason
