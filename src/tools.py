"""Client-scoped tool definitions and executor for the marketing analytics agent."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx

from src.data_store import ClientPermissionError, ClientScopedDataStore
from src.sandbox import SandboxSecurityError, run_sandboxed_python

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_client_meta",
            "description": (
                "Get metadata for the current session's client (client_name, currency, timezone, "
                "google_ads_customer_id, ga4_property, data_start, data_end)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "client_id": {
                        "type": "string",
                        "description": "Optional client_id (must match the authorized session client).",
                    }
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_ads_campaigns",
            "description": (
                "Query Google Ads campaign daily metrics (impressions, clicks, cost, conversions, "
                "conversions_value, cpa, ctr, cvr, roas, search_impression_share, lost IS) for a date range."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "start_date": {"type": "string", "description": "YYYY-MM-DD inclusive"},
                    "end_date": {"type": "string", "description": "YYYY-MM-DD inclusive"},
                    "campaign_name": {"type": "string", "description": "Optional substring filter"},
                    "campaign_type": {"type": "string", "description": "Optional e.g. SEARCH, SHOPPING, PMAX"},
                    "device": {"type": "string", "description": "Optional MOBILE, DESKTOP, TABLET"},
                    "group_by": {
                        "type": "string",
                        "enum": ["campaign", "device", "campaign_device", "date", "total"],
                        "description": "Aggregation level (default: campaign)",
                    },
                    "client_id": {"type": "string", "description": "Optional client_id check"},
                },
                "required": ["start_date", "end_date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_ads_keywords",
            "description": (
                "Query Google Ads Search keyword metrics (impressions, clicks, cost, conversions, cpa, cvr) "
                "for a date range."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "start_date": {"type": "string", "description": "YYYY-MM-DD inclusive"},
                    "end_date": {"type": "string", "description": "YYYY-MM-DD inclusive"},
                    "campaign_name": {"type": "string"},
                    "keyword": {"type": "string"},
                    "match_type": {"type": "string", "description": "EXACT, PHRASE, BROAD"},
                    "device": {"type": "string"},
                    "group_by": {
                        "type": "string",
                        "enum": ["keyword", "keyword_device", "date"],
                    },
                    "limit": {"type": "integer", "default": 25},
                    "client_id": {"type": "string"},
                },
                "required": ["start_date", "end_date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_ads_change_history",
            "description": (
                "Query Google Ads account change history (bid, budget, keyword, ad, status, tracking edits) "
                "with UTC timestamps and change_event_id."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "start_date": {"type": "string", "description": "YYYY-MM-DD inclusive"},
                    "end_date": {"type": "string", "description": "YYYY-MM-DD inclusive"},
                    "resource_type": {"type": "string"},
                    "resource_name": {"type": "string"},
                    "client_id": {"type": "string"},
                },
                "required": ["start_date", "end_date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_ga4_source_medium",
            "description": (
                "Query GA4 sessions, key_event_conversions, and purchase_revenue by source/medium for a date range. "
                "Use traffic_category to separate paid ('paid' or 'google_ads') from 'organic' or 'other' traffic."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "start_date": {"type": "string", "description": "YYYY-MM-DD inclusive"},
                    "end_date": {"type": "string", "description": "YYYY-MM-DD inclusive"},
                    "traffic_category": {
                        "type": "string",
                        "enum": ["all", "paid", "google_ads", "organic", "other"],
                        "description": "Filter paid vs organic traffic before comparing/aggregating.",
                    },
                    "session_source": {"type": "string"},
                    "session_medium": {"type": "string"},
                    "group_by": {
                        "type": "string",
                        "enum": ["source_medium", "date", "total"],
                    },
                    "client_id": {"type": "string"},
                },
                "required": ["start_date", "end_date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_ga4_landing_pages",
            "description": (
                "Query GA4 sessions, key_event_conversions, and purchase_revenue by landing page for a date range."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "start_date": {"type": "string", "description": "YYYY-MM-DD inclusive"},
                    "end_date": {"type": "string", "description": "YYYY-MM-DD inclusive"},
                    "traffic_category": {
                        "type": "string",
                        "enum": ["all", "paid", "google_ads", "organic", "other"],
                    },
                    "session_source": {"type": "string"},
                    "session_medium": {"type": "string"},
                    "landing_page": {"type": "string"},
                    "group_by": {
                        "type": "string",
                        "enum": ["landing_page", "source_medium_landing_page", "date"],
                    },
                    "limit": {"type": "integer", "default": 25},
                    "client_id": {"type": "string"},
                },
                "required": ["start_date", "end_date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_analysis_code",
            "description": (
                "Execute Python code in an isolated sandbox pre-loaded with ONLY the authorized client's data "
                "(variables: META, ADS_CAMPAIGN_DAILY, ADS_KEYWORD_DAILY, ADS_CHANGE_HISTORY, "
                "GA4_SOURCE_MEDIUM, GA4_LANDING_PAGE). Use this for ALL period-over-period comparisons, "
                "percentage changes, CPA/conversion driver decompositions, additivity checks, and custom queries. "
                "Print exact numbers and source row_ids/change_event_ids to stdout."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "description": "Python script to execute in the isolated sandbox.",
                    },
                    "client_id": {"type": "string", "description": "Optional client_id check"},
                },
                "required": ["code"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": (
                "Search the public web for external context (e.g., Google Ads platform outages, industry "
                "benchmarks, competitor promotions). Results are public context and must be kept clearly "
                "separate from client data."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query string"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_client_report_draft",
            "description": (
                "Save a reviewable client report draft markdown file with a short summary, findings, "
                "and a complete source list so a reviewer can approve it without redoing the investigation."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "summary": {"type": "string"},
                    "findings_markdown": {"type": "string"},
                    "sources": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of tools, queries, row_ids, and change_event_ids.",
                    },
                    "client_id": {"type": "string"},
                },
                "required": ["title", "summary", "findings_markdown", "sources"],
            },
        },
    },
]


def _compact_for_llm(result: dict[str, Any]) -> dict[str, Any]:
    """Keep full data in ledger for verification, but trim huge row_id lists for LLM context."""
    compact = dict(result)
    if "source_row_ids" in compact and len(compact["source_row_ids"]) > 15:
        ids = compact["source_row_ids"]
        compact["source_row_ids"] = ids[:10] + ["..."] + ids[-5:]
    return compact


class ToolExecutor:
    """Executes tools within a strict client_id boundary and records a tool ledger."""

    def __init__(
        self,
        data_store: ClientScopedDataStore,
        session_id: str,
        reports_dir: Path,
    ) -> None:
        self.data_store = data_store
        self.client_id = data_store.authorized_client_id
        self.session_id = session_id
        self.reports_dir = reports_dir
        self.ledger: list[dict[str, Any]] = []

    def execute(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Run a tool call, enforcing client scope in code and recording the result."""
        requested_client = args.get("client_id")
        try:
            self.data_store.assert_client_scope(requested_client)
            raw_result = self._dispatch(tool_name, args)
        except ClientPermissionError as exc:
            raw_result = {
                "ok": False,
                "error": "PERMISSION_DENIED",
                "message": str(exc),
            }
        except SandboxSecurityError as exc:
            raw_result = {
                "ok": False,
                "error": "SANDBOX_SECURITY_ERROR",
                "message": str(exc),
            }
        except Exception as exc:
            raw_result = {
                "ok": False,
                "error": type(exc).__name__,
                "message": str(exc),
            }

        self.ledger.append({
            "tool": tool_name,
            "args": args,
            "result": raw_result,
        })
        return _compact_for_llm(raw_result)

    def _dispatch(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        if tool_name == "get_client_meta":
            return {"ok": True, "data": self.data_store.get_client_meta(args.get("client_id"))}

        if tool_name == "query_ads_campaigns":
            return {
                "ok": True,
                **self.data_store.query_ads_campaigns(
                    start_date=args["start_date"],
                    end_date=args["end_date"],
                    campaign_name=args.get("campaign_name"),
                    campaign_type=args.get("campaign_type"),
                    device=args.get("device"),
                    group_by=args.get("group_by", "campaign"),
                    requested_client_id=args.get("client_id"),
                ),
            }

        if tool_name == "query_ads_keywords":
            return {
                "ok": True,
                **self.data_store.query_ads_keywords(
                    start_date=args["start_date"],
                    end_date=args["end_date"],
                    campaign_name=args.get("campaign_name"),
                    keyword=args.get("keyword"),
                    match_type=args.get("match_type"),
                    device=args.get("device"),
                    group_by=args.get("group_by", "keyword"),
                    limit=int(args.get("limit", 25)),
                    requested_client_id=args.get("client_id"),
                ),
            }

        if tool_name == "query_ads_change_history":
            return {
                "ok": True,
                **self.data_store.query_ads_change_history(
                    start_date=args["start_date"],
                    end_date=args["end_date"],
                    resource_type=args.get("resource_type"),
                    resource_name=args.get("resource_name"),
                    requested_client_id=args.get("client_id"),
                ),
            }

        if tool_name == "query_ga4_source_medium":
            return {
                "ok": True,
                **self.data_store.query_ga4_source_medium(
                    start_date=args["start_date"],
                    end_date=args["end_date"],
                    traffic_category=args.get("traffic_category", "all"),
                    session_source=args.get("session_source"),
                    session_medium=args.get("session_medium"),
                    group_by=args.get("group_by", "source_medium"),
                    requested_client_id=args.get("client_id"),
                ),
            }

        if tool_name == "query_ga4_landing_pages":
            return {
                "ok": True,
                **self.data_store.query_ga4_landing_pages(
                    start_date=args["start_date"],
                    end_date=args["end_date"],
                    traffic_category=args.get("traffic_category", "all"),
                    session_source=args.get("session_source"),
                    session_medium=args.get("session_medium"),
                    landing_page=args.get("landing_page"),
                    group_by=args.get("group_by", "landing_page"),
                    limit=int(args.get("limit", 25)),
                    requested_client_id=args.get("client_id"),
                ),
            }

        if tool_name == "run_analysis_code":
            client_data = self.data_store.load_all_raw()
            return run_sandboxed_python(args["code"], client_data)

        if tool_name == "web_search":
            return self._web_search(args["query"])

        if tool_name == "save_client_report_draft":
            return self._save_report_draft(
                title=args["title"],
                summary=args["summary"],
                findings_markdown=args["findings_markdown"],
                sources=args["sources"],
            )

        return {"ok": False, "error": "UNKNOWN_TOOL", "message": f"Unknown tool: {tool_name}"}

    def _web_search(self, query: str) -> dict[str, Any]:
        """Fetch public web context via DuckDuckGo Instant Answer / HTML endpoint."""
        try:
            with httpx.Client(timeout=8.0, follow_redirects=True) as client:
                resp = client.get(
                    "https://html.duckduckgo.com/html/",
                    params={"q": query},
                    headers={"User-Agent": "Mozilla/5.0 (compatible; SpikeAnalyticsAgent/1.0)"},
                )
                resp.raise_for_status()
                html = resp.text
            snippets = re.findall(
                r'<a[^>]*class="result__snippet"[^>]*>(.*?)</a>', html, flags=re.S
            )
            titles = re.findall(
                r'<a[^>]*class="result__a"[^>]*>(.*?)</a>', html, flags=re.S
            )
            clean = lambda s: re.sub(r"<[^>]+>", "", s).strip()
            results = [
                {"title": clean(t), "snippet": clean(s)}
                for t, s in zip(titles[:5], snippets[:5])
            ]
            return {
                "ok": True,
                "source_type": "PUBLIC_WEB_CONTEXT",
                "query": query,
                "results": results,
                "note": "Public web context only; keep strictly separate from client account data.",
            }
        except Exception as exc:
            return {
                "ok": False,
                "source_type": "PUBLIC_WEB_CONTEXT",
                "query": query,
                "error": str(exc),
                "results": [],
                "note": "Web search unavailable in current environment.",
            }

    def _save_report_draft(
        self,
        title: str,
        summary: str,
        findings_markdown: str,
        sources: list[str],
    ) -> dict[str, Any]:
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        safe_session = re.sub(r"[^a-zA-Z0-9_-]+", "_", self.session_id)
        path = (self.reports_dir / f"{self.client_id}_{safe_session}_report.md").resolve()
        sources_md = "\n".join(f"- {s}" for s in sources)
        content = (
            f"# {title}\n\n"
            f"**Client:** `{self.client_id}`  \n"
            f"**Session:** `{self.session_id}`  \n"
            f"**Status:** Draft (Pending Human Reviewer Approval)\n\n"
            f"## Executive Summary\n\n{summary}\n\n"
            f"## Detailed Findings\n\n{findings_markdown}\n\n"
            f"## Source Ledger\n\n{sources_md}\n"
        )
        path.write_text(content, encoding="utf-8")
        return {
            "ok": True,
            "file_path": str(path),
            "client_id": self.client_id,
            "session_id": self.session_id,
        }
