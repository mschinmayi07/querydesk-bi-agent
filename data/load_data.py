"""
One-time ETL: loads the Superstore CSV into a local DuckDB file.

Run this whenever data/raw/superstore.csv changes to (re)build
data/superstore.duckdb. The MCP server (mcp_server/server.py) opens this
same file in READ-ONLY mode, so nothing downstream of this script can
ever modify the data.
"""

import duckdb
import pandas as pd
from pathlib import Path

# Paths are relative to this file so the script works regardless of the
# directory it's run from.
BASE_DIR = Path(__file__).resolve().parent
CSV_PATH = BASE_DIR / "raw" / "superstore.csv"
DB_PATH = BASE_DIR / "superstore.duckdb"

# This classic Kaggle CSV export is Windows-1252 encoded, not UTF-8 (it
# contains a handful of non-ASCII bytes in product names). Reading it as
# UTF-8 raises a decode error, so we read it with pandas first instead of
# handing the raw file straight to DuckDB's CSV reader.
CSV_ENCODING = "cp1252"

# The source column names have spaces (e.g. "Order Date"), which would force
# every agent-generated SQL query to remember to double-quote identifiers --
# an easy way for an LLM to produce broken SQL. Renaming to snake_case here,
# once, sidesteps that entirely.
COLUMN_RENAMES = {
    "Row ID": "row_id",
    "Order ID": "order_id",
    "Order Date": "order_date",
    "Ship Date": "ship_date",
    "Ship Mode": "ship_mode",
    "Customer ID": "customer_id",
    "Customer Name": "customer_name",
    "Segment": "segment",
    "Country": "country",
    "City": "city",
    "State": "state",
    "Postal Code": "postal_code",
    "Region": "region",
    "Product ID": "product_id",
    "Category": "category",
    "Sub-Category": "sub_category",
    "Product Name": "product_name",
    "Sales": "sales",
    "Quantity": "quantity",
    "Discount": "discount",
    "Profit": "profit",
}


def load():
    df = pd.read_csv(CSV_PATH, encoding=CSV_ENCODING)
    df = df.rename(columns=COLUMN_RENAMES)

    # Source dates are M/D/YYYY strings, not ISO -- parse them explicitly
    # rather than relying on type inference.
    df["order_date"] = pd.to_datetime(df["order_date"], format="%m/%d/%Y")
    df["ship_date"] = pd.to_datetime(df["ship_date"], format="%m/%d/%Y")

    # Connect read-write (default mode) since this script's whole job is to
    # write the table. The MCP server connects to this same file separately,
    # in read-only mode.
    con = duckdb.connect(str(DB_PATH))

    con.execute("DROP TABLE IF EXISTS orders")
    # `df` is picked up directly from this function's local scope -- DuckDB
    # can query pandas DataFrames by variable name without a separate import step.
    # order_date/ship_date are cast to DATE (dropping the time-of-day component,
    # which the source data never had) instead of the TIMESTAMP type pandas defaults to.
    con.execute("""
        CREATE TABLE orders AS
        SELECT * EXCLUDE (order_date, ship_date),
            order_date::DATE AS order_date,
            ship_date::DATE AS ship_date
        FROM df
    """)

    # --- sanity check output, printed every time this script runs ---
    print(f"Loaded {DB_PATH.name} from {CSV_PATH.name}\n")

    print("Schema:")
    schema = con.execute("DESCRIBE orders").fetchall()
    for col_name, col_type, *_ in schema:
        print(f"  {col_name:<15} {col_type}")

    row_count = con.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    print(f"\nRow count: {row_count}")

    date_min, date_max = con.execute(
        "SELECT MIN(order_date), MAX(order_date) FROM orders"
    ).fetchone()
    print(f"Order date range: {date_min} to {date_max}")

    con.close()


if __name__ == "__main__":
    load()
