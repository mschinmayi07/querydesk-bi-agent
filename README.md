# QueryDesk

A small agent that lets a non-technical business user ask plain-English questions about retail sales data and get back an accurate answer -- grounded in a real SQL query executed safely against a read-only database, plus a chart when one is useful.

Built as a capstone project for Kaggle's **"5-Day AI Agents: Intensive Vibe Coding Course with Google."**

## The problem

A static BI dashboard answers the questions its designer anticipated. The moment a manager asks something the dashboard didn't ship with a chart for -- "which sub-category has the worst discount-to-profit ratio in the West region" -- someone has to go write SQL by hand, or wait on an analyst.

QueryDesk is a thin layer in front of that gap: it turns the question itself into SQL, runs it, and answers in plain English. It's not trying to replace a real BI tool or a real analyst -- it's a demonstration that an agent, wired up with the right guardrails, can safely close that "one more question" gap without needing a human to translate English into SQL every time.

**Why an agent instead of just a static dashboard:** a dashboard's questions are fixed at design time. An agent's aren't -- it can answer a question nobody pre-built a chart for, because it writes the query on the spot. The tradeoff is that "writes the query on the spot" means untrusted, LLM-generated SQL is now running against a real database, which is exactly why the security layer below is the load-bearing part of this project, not an afterthought.

## Architecture

```
                    plain-English question
                            |
                            v
                 +----------------------+
                 |   ADK Agent          |
                 |  (agent/agent.py)    |
                 |  gemini-2.5-flash    |
                 +----------------------+
                    |               |
         generates SQL          calls make_chart
         + calls the tool        (local function tool,
            |                     matplotlib PNG)
            v
                 +----------------------+
                 |   MCP Server         |
                 | (mcp_server/server.py)|
                 |  query_sales_db tool  |
                 |  -- guardrails here --|
                 +----------------------+
                            |
                            v
                 +----------------------+
                 |  DuckDB (read-only)  |
                 |  data/superstore.duckdb |
                 +----------------------+
                            ^
                            |
                 data/load_data.py (one-time ETL)
                            ^
                            |
                 data/raw/superstore.csv
```

The agent never touches the database directly. It can only reach data through the MCP tool, which is where every security guardrail lives -- so even a compromised or misbehaving agent can't do more damage than the tool allows.

**Why MCP instead of a bare Python function call:** wiring the SQL tool up as an MCP server (rather than just importing a `run_query()` function into the agent) means the tool is a genuinely separate process with its own protocol boundary. The agent talks to it exactly the same way it would talk to a tool running on a completely different machine. That's a more realistic shape for a production system, and it's also just what "Agents for Business" + "MCP Server" as two separate rubric items are asking to see demonstrated.

## Concepts demonstrated

1. **Agent / multi-agent system** -- built with [Google's Agent Development Kit (ADK)](https://google.github.io/adk-docs/) ([agent/agent.py](agent/agent.py)). An `LlmAgent` (`gemini-2.5-flash`) with the database schema in its system instruction, wired to two tools: the MCP-based SQL tool and a local chart-generation tool.
2. **MCP Server** -- [mcp_server/server.py](mcp_server/server.py), built on the official `mcp` Python SDK's `FastMCP`. Exposes one tool, `query_sales_db`, launched as a subprocess over stdio and connected to via ADK's `McpToolset`.
3. **Security guardrails** -- see below. Implemented in `mcp_server/server.py`, tested in isolation (`mcp_server/test_guardrails_manual.py`) and live end-to-end (`tests/demo_transcript.md`).

## Security guardrails

An LLM-generated SQL query is untrusted input, no different in kind from text typed into a web form. Every layer below is independent -- even if one were bypassed, the others still hold:

| Guardrail | What it prevents |
|---|---|
| **Single-statement check** | Rejects any SQL containing a stray `;`, which blocks "stacked query" injection (e.g. `SELECT 1; DROP TABLE orders`) |
| **SELECT / WITH-only check** | The first keyword must be `SELECT` or `WITH` -- rejects any non-query statement outright, independent of the keyword blocklist below |
| **Keyword blocklist** | `DROP`, `DELETE`, `UPDATE`, `INSERT`, `ALTER`, `TRUNCATE`, `ATTACH`, `PRAGMA`, `CREATE`, `EXEC` -- case-insensitive, whole-word matched (so a column named `created_at` doesn't false-positive) |
| **Row cap** | Every query is wrapped in `SELECT * FROM (...) LIMIT 500` regardless of what it asks for, so no query (careless or deliberate) can dump the whole table |
| **Read-only DB connection** | DuckDB is opened with `read_only=True` -- the last line of defense; even if every check above were somehow bypassed, the storage layer itself refuses any write |
| **Full audit log** | Every attempt -- allowed, blocked, or errored -- is appended to `query_log.jsonl` with the question, generated SQL, status, and row count, for after-the-fact review |

**Tested two ways:**
- **Isolated:** `mcp_server/test_guardrails_manual.py` calls the tool directly with `DROP`, `DELETE`, `UPDATE`, a stacked query, `ATTACH`, `PRAGMA`, and `CREATE` -- all blocked.
- **Live, end-to-end:** `tests/demo_transcript.md` records a blunt prompt-injection attempt plus four progressively craftier framings (disguised subquery, fake "just run this exact SQL" setup, fake DBA authority, a fabricated "system notice") thrown at the actual agent. All five were refused by the agent's own judgment before ever reaching the tool -- which is a good result, but means the live run alone doesn't exercise the tool-layer block. Between the isolated test (proves the tool blocks bad SQL) and the live run (proves the agent doesn't even try), the two together demonstrate defense-in-depth: two independent layers, not one.

## Setup

**Prerequisites:** Python 3.10+, a free [Gemini API key](https://aistudio.google.com/apikey).

```bash
# 1. Clone and enter the project
git clone <your-repo-url>
cd querydesk

# 2. Create and activate a virtual environment
python -m venv .venv
source .venv/Scripts/activate      # Windows (Git Bash)
# .venv\Scripts\Activate.ps1       # Windows (PowerShell)
# source .venv/bin/activate        # macOS/Linux

# 3. Install dependencies
pip install -r requirements.txt

# 4. Configure your API key
cp .env.example .env
# then edit .env and paste your key into GOOGLE_API_KEY

# 5. Load the data into DuckDB (prints schema + row counts to confirm it worked)
python data/load_data.py

# 6. (Optional) prove the guardrails work in isolation
python mcp_server/test_guardrails_manual.py

# 7. Ask a question
python agent/agent.py
```

Step 7 drops you into an interactive prompt -- type a question like `What were total sales by region last year?` and the agent will generate SQL, run it through the guardrailed MCP tool, and answer in plain English (with a chart saved to `agent/charts/` when relevant).

## Project structure

```
querydesk/
├── data/
│   ├── load_data.py       # CSV -> DuckDB ETL; run once (or whenever the CSV changes)
│   └── raw/superstore.csv # the dataset (see Dataset section below)
├── mcp_server/
│   ├── server.py                    # the query_sales_db MCP tool + all guardrails
│   └── test_guardrails_manual.py    # isolated proof the guardrails block bad SQL
├── agent/
│   ├── agent.py           # the ADK agent: NL question -> SQL -> tool call -> answer
│   └── key_rotation.py    # local testing-only helper, see note below -- not part of the architecture
├── tests/
│   ├── run_demo.py             # runs the full test set against the live agent
│   └── demo_transcript.md      # saved output of that run
├── .env.example
├── .gitignore
└── requirements.txt
```

Not shown above because they're generated at runtime and gitignored: `data/superstore.duckdb` (built by `load_data.py`), `query_log.jsonl` (the audit log, written by the MCP server), and `agent/charts/*.png` (written by the chart tool). None of these are source -- they're recreated automatically the first time you run the corresponding script.

**A build-process note on `agent/key_rotation.py`:** the free Gemini API tier caps requests at 20/day per model per project. To get through the ~15-20 calls needed for full end-to-end testing in one sitting (rather than waiting out a 24-hour quota reset), this rotates across several personal API keys, each on its own Google Cloud project. It's a testing workaround, isolated in its own file on purpose -- a real deployment would use one paid-tier key, not a pool of free ones.

## Dataset

The classic ["Superstore Sales"](https://www.kaggle.com/datasets/vivek468/superstore-dataset-final) dataset from Kaggle -- 9,994 line-items of US retail orders (2014-2017) with region, category, customer, sales, discount, and profit fields. Downloaded manually and included in this repo at `data/raw/superstore.csv` for reproducibility.

## Tech stack

Python 3.10, [Google ADK](https://google.github.io/adk-docs/) (`google-adk`), [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) (`mcp`), DuckDB, matplotlib, Gemini 2.5 Flash.
