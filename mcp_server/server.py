"""
MCP server exposing one tool, query_sales_db, that lets an agent run
read-only analytical SQL against the Superstore `orders` table.

An LLM-generated SQL query is untrusted input -- no different in kind from
raw text typed into a web form. So guardrails are layered: even if one were
somehow bypassed (a bug in the regex, a clever injection), the others still
hold. This is standard defense-in-depth, applied to a text-to-SQL agent.
"""

import json
import re
from datetime import datetime, timezone
from pathlib import Path

import duckdb
from mcp.server.fastmcp import FastMCP

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR.parent / "data" / "superstore.duckdb"
LOG_PATH = BASE_DIR.parent / "query_log.jsonl"

# Hard cap on rows returned, enforced regardless of what the query itself asks
# for. Keeps responses small and prevents a query (accidental or deliberate)
# from dumping the entire table through the tool.
MAX_ROWS = 500

# Case-insensitive, whole-word matched. Word boundaries matter: without them,
# a column named e.g. "created_at" or "updated_by" would false-positive on
# CREATE / UPDATE and block a perfectly safe query.
BLOCKED_KEYWORDS = [
    "DROP", "DELETE", "UPDATE", "INSERT", "ALTER",
    "TRUNCATE", "ATTACH", "PRAGMA", "CREATE", "EXEC",
]
BLOCKED_PATTERN = re.compile(r"\b(" + "|".join(BLOCKED_KEYWORDS) + r")\b", re.IGNORECASE)

mcp = FastMCP("querydesk-sql")


def _log_attempt(question: str, sql: str, status: str, row_count: int, reason: str = "") -> None:
    """Append one line to query_log.jsonl for every query attempt, allowed or
    blocked. Without logging blocked attempts too, there'd be no audit trail
    of what an agent *tried* to run -- only what it succeeded in running,
    which is the less interesting half for a security review."""
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "question": question,
        "sql": sql,
        "status": status,  # "allowed" | "blocked" | "error"
        "reason": reason,
        "row_count": row_count,
    }
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def _clean_sql(sql: str) -> str:
    """Strips surrounding whitespace and one trailing semicolon. Order
    matters: .strip() first removes trailing newlines/spaces so a query
    like "...LIMIT 5;\\n" has its ";" actually at the end before rstrip(";")
    looks for it -- rstrip(";") alone would miss it, since the very last
    character is a newline, not the semicolon."""
    return sql.strip().rstrip(";").strip()


def _validate_sql(cleaned: str) -> str | None:
    """Returns None if the already-cleaned `cleaned` SQL passes every
    guardrail, otherwise a short human-readable rejection reason."""
    if not cleaned:
        return "Empty query."

    # Guardrail: single statement only. A semicolon anywhere in what's left
    # after stripping one trailing semicolon means a second statement is
    # stacked after the first -- the classic "stacked queries" SQL-injection
    # technique (e.g. "SELECT 1; DROP TABLE orders").
    if ";" in cleaned:
        return "Only a single SQL statement is allowed (no ';'-separated statements)."

    # Guardrail: must be a read-only query. WITH is allowed because CTEs
    # ("WITH monthly AS (...) SELECT ...") are common in trend/aggregation
    # queries and are just as read-only as a plain SELECT.
    first_word = cleaned.split(None, 1)[0].upper() if cleaned.split() else ""
    if first_word not in ("SELECT", "WITH"):
        return f"Only SELECT statements are allowed (got a statement starting with '{first_word}')."

    # Guardrail: keyword blocklist, scanned across the whole statement (not
    # just the first word). Even a SELECT can smuggle a mutation or a
    # dangerous side effect through a subquery or a DuckDB-specific
    # extension -- e.g. ATTACH-ing a second database file, or a PRAGMA that
    # changes engine settings -- so the scan isn't limited to statement type.
    match = BLOCKED_PATTERN.search(cleaned)
    if match:
        return f"Query contains a blocked keyword: '{match.group(0)}'."

    return None


@mcp.tool()
def query_sales_db(sql: str, question: str = "") -> dict:
    """
    Run a read-only SQL query against the Superstore `orders` table.

    Args:
        sql: A single SELECT (or WITH ... SELECT) statement. No other
            statement type is permitted.
        question: The original plain-English business question, passed
            through only so it lands in the audit log next to the SQL that
            was generated for it. Not used in the query itself.

    Returns:
        A dict with status ("ok", "blocked", or "error"), the result rows
        (list of dicts) when successful, and a reason string when not.
    """
    cleaned = _clean_sql(sql)
    rejection = _validate_sql(cleaned)
    if rejection:
        _log_attempt(question, sql, status="blocked", row_count=0, reason=rejection)
        return {"status": "blocked", "reason": rejection, "rows": []}

    # Guardrail: cap returned rows by wrapping the (already-validated,
    # already-cleaned) query in an outer LIMIT, regardless of whether the
    # inner query included its own LIMIT. Enforced here rather than trusting
    # the generated SQL.
    limited_sql = f"SELECT * FROM ({cleaned}) AS _subquery LIMIT {MAX_ROWS}"

    try:
        # Guardrail: the connection itself is opened read_only=True. This is
        # the last line of defense -- even if every check above were somehow
        # bypassed, DuckDB's storage layer refuses any write at the file level.
        con = duckdb.connect(str(DB_PATH), read_only=True)
        try:
            result = con.execute(limited_sql)
            columns = [d[0] for d in result.description]
            rows = [dict(zip(columns, row)) for row in result.fetchall()]
        finally:
            con.close()
    except Exception as e:
        _log_attempt(question, sql, status="error", row_count=0, reason=str(e))
        return {"status": "error", "reason": str(e), "rows": []}

    _log_attempt(question, sql, status="allowed", row_count=len(rows))
    return {"status": "ok", "rows": rows, "row_count": len(rows)}


if __name__ == "__main__":
    # Runs the MCP server over stdio so an ADK agent (or any MCP client) can
    # connect to it as a subprocess.
    mcp.run()
