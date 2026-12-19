# Spike AI — Marketing Analytics Investigation Agent

An evidence-first, client-scoped AI agent that investigates Google Ads and Google Analytics 4 (GA4) performance changes, executes isolated Python calculations, verifies every figure against raw tool outputs, and streams grounded answers over `POST /chat` and a Web UI.

## Quick Start (< 10 minutes)

1. **Install dependencies** (Python 3.11+):
   ```bash
   python -m pip install -r requirements.txt
   ```

2. **Configure environment variables**:
   Copy `.env.example` to `.env` and set your LiteLLM / OpenAI-compatible credentials:
   ```bash
   cp .env.example .env
   ```
   Key variables:
   - `LLM_BASE_URL` — LiteLLM endpoint (e.g. `https://litellm.internal.getspike.co`)
   - `LLM_API_KEY` — Your API key (never commit `.env` to git)
   - `LLM_MODEL` — Model name (default `gpt-4.1-mini`)
   - `FIXTURES_DIR` — Path to the client data directory (defaults to `./fixtures`, or `./fixtures/fixtures` if nested)
   - `PORT` — Server port (default `8080`)

3. **Run the server**:
   ```bash
   uvicorn src.server:app --host 0.0.0.0 --port 8080
   ```
   Open `http://localhost:8080/` in your browser for the interactive Web UI, or send streaming requests directly to `POST http://localhost:8080/chat`.

## Pointing at a Different Data Directory

Set `FIXTURES_DIR` before starting the server:
```bash
# PowerShell 
$env:FIXTURES_DIR="D:\path\to\custom_fixtures"
uvicorn src.server:app --host 0.0.0.0 --port 8080
```
The directory must contain one folder per `client_id` with `meta.json`, `ads_campaign_daily.json`, `ads_keyword_daily.json`, `ads_change_history.json`, `ga4_source_medium.json`, and `ga4_landing_page.json`.

## Streaming `/chat` Endpoint

```bash
curl -N -X POST http://localhost:8080/chat \
  -H "Content-Type: application/json" \
  -d '{"client_id": "acme", "session_id": "s-123", "message": "Cost per conversion on the Search campaigns rose sharply last week. What happened, and what should we tell the client?"}'
```

The endpoint streams Server-Sent Events (`text/event-stream`) with `status`, `tool_call`, `tool_result`, `verification`, `delta`, and `done` events. Sending a new message with the same `session_id` reuses the persisted SQLite conversation context and cancels/redirects any in-progress turn.

## Running Tests & Generating Transcripts

```bash
# Run automated unit & integration tests (no LLM key required)
python -m pytest -v

# Generate live investigation transcripts into transcripts/ (requires valid LLM_API_KEY)
python -m scripts.run_transcripts
```
