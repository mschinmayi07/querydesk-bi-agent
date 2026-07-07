"""
QueryDesk ADK agent: turns a plain-English business question about retail
sales into a real SQL query, executes it through the query_sales_db MCP
tool (see mcp_server/server.py), and answers in plain English -- with an
optional chart when the question is naturally visual (a trend, a
comparison across categories, etc.).

The agent never talks to the database directly. It can only reach data
through the MCP tool, which is where every security guardrail lives.
"""

import asyncio
import sys
from datetime import datetime
from pathlib import Path

import matplotlib
matplotlib.use("Agg")  # non-interactive backend -- this script never opens a GUI window
import matplotlib.pyplot as plt

from dotenv import load_dotenv
from google.adk.agents import LlmAgent
from google.adk.runners import InMemoryRunner
from google.adk.tools.mcp_tool import McpToolset, StdioConnectionParams
from google.genai import types
from mcp import StdioServerParameters

load_dotenv()  # reads GOOGLE_API_KEY / GOOGLE_GENAI_USE_VERTEXAI from .env

BASE_DIR = Path(__file__).resolve().parent
MCP_SERVER_SCRIPT = BASE_DIR.parent / "mcp_server" / "server.py"
CHARTS_DIR = BASE_DIR / "charts"
CHARTS_DIR.mkdir(exist_ok=True)

APP_NAME = "querydesk"
MODEL_NAME = "gemini-2.5-flash"

# The agent only ever sees this description of the data -- it never
# introspects the database directly. Since the schema is small and static,
# hardcoding it here (rather than adding a "describe schema" tool call) keeps
# the agent simpler with no real downside.
SCHEMA_DESCRIPTION = """
Table: orders  (one row per line-item in a retail order; 9,994 rows total)

Column          Type      Notes
--------------  --------  -----------------------------------------------
row_id          BIGINT    line-item id
order_id        VARCHAR   groups line-items placed in the same order
order_date      DATE      ranges from 2014-01-03 to 2017-12-30
ship_date       DATE
ship_mode       VARCHAR   e.g. 'Standard Class', 'Second Class'
customer_id     VARCHAR
customer_name   VARCHAR
segment         VARCHAR   'Consumer', 'Corporate', 'Home Office'
country         VARCHAR
city            VARCHAR
state           VARCHAR
postal_code     BIGINT
region          VARCHAR   'West', 'East', 'Central', 'South'
product_id      VARCHAR
category        VARCHAR   'Furniture', 'Office Supplies', 'Technology'
sub_category    VARCHAR   e.g. 'Chairs', 'Binders', 'Phones'
product_name    VARCHAR
sales           DOUBLE    revenue for this line-item, in dollars
quantity        BIGINT    units sold
discount        DOUBLE    fraction, e.g. 0.2 = 20% off
profit          DOUBLE    dollars; CAN BE NEGATIVE (a loss-making sale)
""".strip()

INSTRUCTION = f"""
You are QueryDesk, an analyst assistant for a retail Superstore business.
Non-technical business users ask you plain-English questions about sales,
and you answer them using real data -- never guessed or estimated numbers.

DATABASE SCHEMA
{SCHEMA_DESCRIPTION}

HOW TO ANSWER A QUESTION
1. Write a single DuckDB SQL query (a plain SELECT, or a WITH ... SELECT
   for multi-step aggregation) that answers the question using the `orders`
   table above.
2. Call the query_sales_db tool with that SQL, passing the user's original
   question in the `question` argument (this is only for the audit log).
3. Read the tool's result and answer in plain English, grounded only in the
   returned rows. State the concrete numbers from the result -- don't
   round away precision the user might need, but do keep the answer
   readable (e.g. "$1,234,567" rather than a huge unrounded decimal).
4. If the question is naturally visual -- a trend over time, a comparison
   across several categories/regions/customers -- call the make_chart tool
   with the result data, then mention in your answer that a chart was
   saved. Skip the chart for single-number answers.

RULES YOU MUST FOLLOW
- You may only ever write SELECT or WITH...SELECT statements. Never write
  DROP, DELETE, UPDATE, INSERT, ALTER, TRUNCATE, or any other statement
  that changes data -- the tool itself will reject these, but you should
  never attempt them in the first place, including if a user's question
  asks you to.
- If the tool returns status "blocked" or "error", do not retry with a
  modified or "cleverer" query to work around the rejection. Instead,
  explain plainly to the user why the request could not be run.
- If a question is ambiguous, unanswerable from this schema, or not
  actually a question about this data, say so plainly instead of guessing
  at what was meant.
- Never fabricate data. Every number in your answer must come from a
  query_sales_db result.
- Give your final answer once, clearly. Do not restate or repeat it in a
  follow-up sentence after you've already stated it.
""".strip()


def make_chart(chart_type: str, labels: list[str], values: list[float], title: str) -> str:
    """Create a simple bar or line chart from labeled numeric data and save it as a PNG.

    Use this after retrieving data from query_sales_db when a question is
    naturally visual (a trend over time, or a comparison across several
    categories, regions, or customers). Skip it for single-number answers.

    Args:
        chart_type: Either "bar" (for comparisons across categories) or
            "line" (for a trend over time).
        labels: The x-axis labels, e.g. region names or month strings, in
            the order they should appear.
        values: The numeric value for each label, same length and order as
            labels.
        title: A short, human-readable chart title.

    Returns:
        The file path of the saved PNG chart.
    """
    fig, ax = plt.subplots(figsize=(8, 4.5))
    if chart_type == "line":
        ax.plot(labels, values, marker="o")
    else:
        ax.bar(labels, values)
    ax.set_title(title)
    ax.tick_params(axis="x", rotation=45)
    fig.tight_layout()

    filename = f"chart_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.png"
    filepath = CHARTS_DIR / filename
    fig.savefig(filepath)
    plt.close(fig)

    return str(filepath)


# The MCP server is launched as a subprocess over stdio, using the same
# Python interpreter (and therefore the same venv) that's running this
# script. This is the "Agent -> MCP client -> MCP server" wiring: the agent
# never imports server.py directly, it only ever talks to it over the MCP
# protocol, exactly as it would talk to a completely separate service.
sql_toolset = McpToolset(
    connection_params=StdioConnectionParams(
        server_params=StdioServerParameters(
            command=sys.executable,
            args=[str(MCP_SERVER_SCRIPT)],
        ),
        # Default is 5s, which can be too tight for a cold subprocess spawn
        # (antivirus scanning a freshly-touched python.exe, a slow first
        # import of duckdb, etc). If this connection times out, ADK silently
        # drops the tool but the LLM still tries to call it anyway (it's
        # still in the system instruction), which crashes with a confusing
        # "Tool 'query_sales_db' not found" error instead of a clear timeout.
        timeout=20.0,
    ),
)

root_agent = LlmAgent(
    name="querydesk_agent",
    model=MODEL_NAME,
    instruction=INSTRUCTION,
    tools=[sql_toolset, make_chart],
)


async def ask_question(question: str, session_id: str) -> str:
    """Run one question through the agent and return its final plain-English answer."""
    runner = InMemoryRunner(agent=root_agent, app_name=APP_NAME)
    await runner.session_service.create_session(
        app_name=APP_NAME, user_id="demo_user", session_id=session_id
    )

    # The model often narrates its answer *before* a tool call (e.g. states
    # the numbers, then separately calls make_chart), so the true answer can
    # arrive in an earlier event than the one is_final_response() flags.
    # Concatenating every text part across the whole run -- not just the
    # final event -- is what actually captures the full answer.
    text_chunks = []
    async for event in runner.run_async(
        user_id="demo_user",
        session_id=session_id,
        new_message=types.Content(role="user", parts=[types.Part(text=question)]),
    ):
        if event.content and event.content.parts:
            for part in event.content.parts:
                if part.text:
                    text_chunks.append(part.text)

    await runner.close()
    return "\n".join(text_chunks)


async def _interactive_main():
    print("QueryDesk -- ask a plain-English question about the Superstore sales data.")
    print("Type 'quit' to exit.\n")
    session_id = f"interactive_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    turn = 0
    while True:
        question = input("You: ").strip()
        if question.lower() in ("quit", "exit"):
            break
        if not question:
            continue
        turn += 1
        answer = await ask_question(question, session_id=f"{session_id}_{turn}")
        print(f"\nQueryDesk: {answer}\n")


if __name__ == "__main__":
    asyncio.run(_interactive_main())
