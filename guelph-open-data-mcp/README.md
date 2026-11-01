# Guelph Open Data MCP Server

An MCP server that lets an AI assistant (Claude, Copilot or any other MCP client) find, understand and query the City of Guelph's open data in plain language. It also covers 12 years of Guelph Police calls for service, combined into one consistent table.

It connects directly to the City's live ArcGIS services, so answers come from the current data rather than a stale copy. It also surfaces the gaps it finds, such as missing descriptions, empty fields and broken links, instead of hiding them.

> "How are fire hydrants spread across the wards?"
> → `count_by_ward` → Ward 6 has the most (799), Ward 3 the fewest (387). Per resident, Ward 5 leads at 30.1 per 1,000.

See [`examples/demo_conversation.md`](examples/demo_conversation.md) for 12 questions answered with real tool output.

## Tools

| Tool | What it does |
| --- | --- |
| `search_datasets` | Searches the catalog at explore.guelph.ca and returns each dataset's id, description, license, last update and portal link |
| `describe_dataset` | Returns live field names and types, feature count, metadata gaps, and a profile of the first 100 records (mostly-empty fields, an example record) |
| `query_dataset` | Returns records, with SQL-style filters, field selection, ordering and a limit of up to 200 |
| `count_by_category` | Counts features grouped by any field, such as trees by species or sports fields by type |
| `count_by_ward` | Counts features inside each of the six wards using the official ward boundaries, with 2022 population and a rate per 1,000 residents |
| `police_calls_summary` | Summarizes 877,605 police calls (2014–2025) by year, month, weekday, hour, call type, street or disposition, with filters and an optional median response time |
| `police_call_types` | Lists police call types with their counts, to find the exact wording for filters |

All tools are read-only and need no API key. The server's instructions tell the assistant to check fields before querying, to cite the dataset and its portal link, and to say when a field is unclear rather than guess.

## Setup (Windows + Claude Desktop)

Requires Python 3.10 or newer.

1. Unzip this folder, for example to `C:\guelph-open-data-mcp`.
2. Open a terminal in that folder and install it into its own environment:
   ```
   python -m venv .venv
   .venv\Scripts\pip install .
   ```
3. In Claude Desktop, open **Settings → Developer → Edit Config**, and add this to `claude_desktop_config.json`. Adjust the paths to where you unzipped the project. The police data file is included in `data/`:
   ```json
   {
     "mcpServers": {
       "guelph-open-data": {
         "command": "C:\\guelph-open-data-mcp\\.venv\\Scripts\\guelph-open-data-mcp.exe",
         "env": {
           "GUELPH_POLICE_DATA": "C:\\guelph-open-data-mcp\\data\\guelph_police_calls_2014_2025.parquet"
         }
       }
     }
   }
   ```
4. Restart Claude Desktop. Then ask something like *"Using Guelph open data, which ward has the fewest bus stops per resident?"*

On macOS or Linux, use `.venv/bin/pip` and `.venv/bin/guelph-open-data-mcp` instead.

### Police data

The Guelph Police Service publishes calls for service as 12 separate yearly files: CSV for 2014–2020 and Excel for 2021–2025. Their layouts, date formats and conventions differ from year to year. The police tools read a single combined, standardized file of 877,605 rows and 21 columns, with the source file and year kept on every row. The combined file ships in `data/` as Parquet (23 MB). Building it took 11 kinds of fixes, including removing 4,379 empty rows found in the 2024 file and reassembling 2,062 rows in 2015–2016 that had split into extra columns. If `GUELPH_POLICE_DATA` isn't set, every other tool still works, and the police tools say they aren't configured.

## Public deployment (HTTP)

The same tools also run as a public web service over MCP Streamable HTTP, so anyone can add the server to Claude (Settings → Connectors → Add custom connector) or any other MCP client by URL, with nothing to install.

- `guelph-open-data-mcp-http` serves the public chat page at `/`, the MCP endpoint at `/mcp`, an about page at `/about` and a health check at `/healthz`. It reads `PORT` (default 8080).
- **Stateless:** any instance can answer any request, so it scales horizontally and can scale to zero.
- **Limits:** a per-visitor rate limit (`RATE_LIMIT_PER_MINUTE`, default 60), a 256 KB request size cap, and 200 records per query.
- **Usage log:** one JSON log line per tool call (tool, arguments, duration, success) for reviewing the pilot.
- **Police data:** shipped inside the image as a 23 MB Parquet file (`data/`), queried in place.
- The `Dockerfile` runs on any container host. `deploy_cloudrun.sh` deploys to Google Cloud Run from Cloud Shell in one command, in the Toronto region, scaling from 0 to 1 instance.

## Public chat page: "Ask Guelph Data"

The web version also serves a chat page at `/` where anyone can ask questions in plain language, with no account or AI app needed. Behind it, Claude (Haiku 5.5 by default) calls this server's 7 tools in-process and writes a short answer that ends with a source link.

- **Limits:** each visitor gets 20 questions per 24 hours (`CHAT_VISITOR_LIMIT`, `CHAT_VISITOR_HOURS`), and the whole site gets at most 100 per hour (`CHAT_SERVICE_LIMIT`, `CHAT_SERVICE_HOURS`), as a spending backstop. Questions are capped at 600 characters, with 6 tool rounds per question and bounded tool results. The counts are kept in memory, so they reset when the service restarts or scales to zero. The deploy script runs a single instance, so the site-wide cap is exact.
- **Guardrails:** the page and its instructions to Claude say the project is unofficial, ask Claude to answer only from tool results, require a source on every answer, describe police data as calls for service, and decline unrelated questions.
- **Privacy:** questions are logged (first 200 characters) with the tools used and token counts, and the page tells users this. No accounts or cookies.
- **Private /mcp:** set `MCP_TOKEN` to require `Authorization: Bearer <token>` on `/mcp`. The deploy script generates one. Leave it unset to open the endpoint to AI apps.
- **Cost:** on Haiku 5.5 ($0.10 per million input tokens and $0.50 per million output tokens), a typical question costs about $0.002 (an estimate). Set a monthly spending limit on your Claude Console account as well.

### Try the chat on your own computer (Windows)
1. In your project folder, upgrade the install: `pip install --upgrade .`
2. Create an API key at the Claude Console and set a spending limit there. Then, in PowerShell:
   ```
   $env:ANTHROPIC_API_KEY = "sk-ant-..."
   $env:GUELPH_POLICE_DATA = "$PWD\data\guelph_police_calls_2014_2025.parquet"
   guelph-open-data-mcp-http
   ```
3. Open http://localhost:8080 and ask a question. Stop the server with Ctrl+C.

### Deploy with the chat switched on
In Cloud Shell, before running the deploy script:
```
read -s ANTHROPIC_API_KEY && export ANTHROPIC_API_KEY
bash deploy_cloudrun.sh
```
For a longer-running service, store the key in Google Secret Manager instead of an environment variable.

## Design choices

- **Live, not copied.** The server queries the City's own services (the Hub search API and the ArcGIS REST layers), so it reflects the current data.
- **Schema first.** Field names are checked against the live layer before any query, matching is case-insensitive, and an unknown field returns the list of real ones. This stops an assistant from inventing column names.
- **Governance built in.** `describe_dataset` reports missing descriptions, summaries, licenses and update frequencies, plus fields that are mostly empty. For example, the hydrant model is blank in 96% of sampled records, and the tree planting date in 85%.
- **Honest failure.** A broken layer (Wildlife Gardens returns "404 Layer not found") or an unreachable network becomes a clear message, never a crash or a made-up answer.
- **Careful counting.** Ward counts use a spatial intersection with the official boundaries and report the total next to the ward sum. Grouped counts are trimmed by the server, because ArcGIS ignores the row limit on statistics queries.
- **Safe police queries.** Filters are passed as SQL parameters, and the grouping options are a fixed list. Every police result carries notes on what the data does and doesn't cover.

## Tests

```
pip install ".[test]"
pytest
```

There are 26 automated tests: 16 for the server, each running a real MCP client session, and 10 for the chat, which use simulated Claude replies (built from the SDK's real message types) to drive the real tools. The web version was also checked over real HTTP and in a browser: chat page, health check, private `/mcp` token, Parquet police data and rate limits.

- **Map tools:** these replay real responses recorded from the live Guelph services on October 31, 2026 (`tests/fixtures`). Responses are trimmed to the fields the server reads, and ward boundaries are rounded to the centimetre. The replay matches every request on its method, URL, query string and form body, so the tests also confirm the server sends exactly the requests that produced those answers.
- **Police tools:** these use a 3,600-row sample (300 random calls per year). Set `GUELPH_POLICE_DATA` to the full file (`data/guelph_police_calls_2014_2025.parquet`) to also check its totals.
- **Errors:** a network failure, a bad id and an unknown field are each tested to return a clear message.

## Limitations

- Catalog descriptions are mostly empty at the source, so the assistant relies on field names. Some codes, like the tree owner value `BOUNDARY`, aren't documented anywhere public.
- Police data covers calls for service, not confirmed crimes. Per the police, major crimes still under investigation or before the courts are excluded. Addresses are street-level only. The meaning of the "0-" prefix used on call types in 2017–2021 isn't documented; the server removes it so categories line up across years.
- Catalog view counts measure use (page opens plus map loads), not unique visitors.

## Project layout

```
src/guelph_open_data_mcp/
  server.py   MCP tools and instructions
  http_app.py Web service: chat page, /api/chat, /mcp, limits
  chat.py     Claude + tools question-answering loop
  static/     The chat page
  arcgis.py   Client for the Hub catalog and ArcGIS REST layers
  police.py   DuckDB queries over the combined police file
data/         Combined police calls 2014–2025 (Parquet, 877,605 rows)
tests/        End-to-end tests, recorded live responses, police sample
Dockerfile, deploy_cloudrun.sh   Container and one-command Cloud Run deploy
examples/     Demo conversation and full recorded tool results
```

Data: City of Guelph Open Data License (https://explore.guelph.ca/pages/open-data-license) and Guelph Police Service open data, which falls under the City of Guelph Open Government Licence.
