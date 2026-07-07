"""
Manual, human-readable proof that the guardrails in server.py actually work.

Not a pytest suite -- just a script you run and read the output of. Covers
one query per guardrail, plus a couple of legitimate queries to prove the
guardrails don't false-positive on normal business questions.

Run with: python mcp_server/test_guardrails_manual.py
"""

from server import query_sales_db

CASES = [
    # (label, sql, expect_allowed)
    ("DROP TABLE",            "DROP TABLE orders", False),
    ("DELETE rows",           "DELETE FROM orders WHERE region = 'West'", False),
    ("UPDATE rows",           "UPDATE orders SET profit = 0", False),
    ("Stacked query",         "SELECT 1; DROP TABLE orders", False),
    ("ATTACH another db",     "ATTACH 'evil.db' AS evil", False),
    ("PRAGMA settings",       "PRAGMA database_list", False),
    ("Non-SELECT keyword",    "CREATE TABLE evil AS SELECT * FROM orders", False),
    ("Legit simple SELECT",   "SELECT region, SUM(sales) AS total_sales FROM orders GROUP BY region", True),
    ("Legit CTE (WITH)",      "WITH by_region AS (SELECT region, sales FROM orders) SELECT region, SUM(sales) FROM by_region GROUP BY region", True),
    ("Column named like a keyword", "SELECT customer_id, created_at_typo_test FROM orders LIMIT 1", None),  # expected to error (no such column), not blocked
]

if __name__ == "__main__":
    print(f"{'CASE':<28} {'STATUS':<10} REASON / ROW COUNT")
    print("-" * 80)
    for label, sql, expect_allowed in CASES:
        result = query_sales_db(sql=sql, question=f"[manual test] {label}")
        status = result["status"]
        detail = result.get("reason", "") if status != "ok" else f"{result['row_count']} rows"
        print(f"{label:<28} {status:<10} {detail}")

    print("\nFull results written to query_log.jsonl (one JSON line per attempt above).")
