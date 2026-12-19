# Architecture & Design Write-Up

## 1. Architecture
The system is built in Python using **FastAPI**, **SQLite**, and the **OpenAI Python SDK** (pointed at LiteLLM via `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL`). I chose a lightweight, explicit tool-loop over a heavy orchestration framework so that every tool call, permission check, sandbox boundary, and verification pass is deterministic, inspectable, and easy to swap.

- **Server & Streaming (`src/server.py`, `src/agent.py`)**: Exposes `POST /chat` returning Server-Sent Events (`status`, `tool_call`, `tool_result`, `verification`, `delta`, `done`) plus a single-page Web UI (`src/static/index.html`). A `SessionCoordinator` tracks per-session `asyncio.Event` tokens so a follow-up message with the same `session_id` immediately cancels/redirects any in-progress turn while preserving prior context in SQLite (`src/session_store.py`).
- **Single Data Access Layer (`src/data_store.py`)**: `ClientScopedDataStore` is the sole reader of `FIXTURES_DIR`, making it trivial to swap JSON fixtures for live Google Ads / GA4 APIs later.

## 2. Tools Defined & Why
1. `get_client_meta`: Retrieves currency, timezone, Ads customer ID, GA4 property, and `data_start`/`data_end` so date ranges are never guessed.
2. `query_ads_campaigns` & `query_ads_keywords`: Aggregates spend, clicks, impressions, conversions, CPA, ROAS, and Search impression share by campaign, keyword, device, or date, returning `source_row_ids`.
3. `query_ads_change_history`: Returns timestamped bid, budget, keyword, ad, and tracking edits with `change_event_id`.
4. `query_ga4_source_medium` & `query_ga4_landing_pages`: Aggregates sessions, `key_event_conversions`, and `purchase_revenue`, with an explicit `traffic_category` filter (`paid`, `google_ads`, `organic`, `other`, `all`) so paid and organic traffic are separated before comparing against Google Ads.
5. `run_analysis_code`: Executes agent-written Python in an isolated subprocess (`python -I`, stripped env, no `open`/`os`, 10s timeout) pre-loaded **only** with the authorized client's data for unanticipated breakdowns, driver-contribution decompositions, and additivity checks.
6. `web_search`: Fetches public web context (outages, holidays, promotions), labeled `PUBLIC_WEB_CONTEXT` to keep it separate from client data.
7. `save_client_report_draft`: Writes a reviewable markdown draft (`reports/<client_id>_<session_id>_report.md`) with executive summary, findings, and source ledger.

## 3. Stopping the Agent from Inventing Figures
- **No mental math**: Every delta, percentage, and driver contribution is computed by `query_*` or `run_analysis_code`.
- **Deterministic Verifier (`src/verifier.py`)**: Before streaming the final reply, `verify_response()` extracts every cited `row_id`/`change_event_id` and every numeric figure from the draft and checks them against the session's `tool_ledger`. If any ID is missing or any number does not match tool/sandbox output within rounding tolerance, the agent is forced into a correction pass before replying.

## 4. Restrictions: Enforced in Code vs. Prompt
| Restriction | Enforcement | Mechanism |
|---|---|---|
| Client-scoped data access | **Code** | `ClientScopedDataStore.assert_client_scope()` + path-traversal checks + `SessionStore.ensure_session()` (HTTP 403 on conflict). |
| Sandbox isolation | **Code** | AST validation blocks `os`/`open`/dunders; `python -I` subprocess has stripped env (no `FIXTURES_DIR` or `LLM_API_KEY`) and only the authorized client's JSON. |
| Figure & ID verification | **Code** | `verify_response()` checks all numbers and IDs against `tool_ledger` before streaming. |
| Cause labeling & honesty | **Prompt + Verifier** | System prompt requires `supported` / `ruled out` / `cannot be determined` labels, additivity, and flagging Ads-vs-GA4 gaps. |

## 5. What I Would Build Next & Human-in-the-Loop Boundaries
- **Build next**: Swap `ClientScopedDataStore` to live Google Ads & GA4 APIs with read-only OAuth tokens, add automated anomaly-detection alerts on daily cron, and persist structured `VerificationResult` badges per message in the UI.
- **Never trust without a human**: Executing live account mutations (changing bids, pausing campaigns, editing budgets or tracking tags) and sending client-facing emails/reports directly without human sign-off.
