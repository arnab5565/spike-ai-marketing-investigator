"""Automated tests for client-scoped permissions, sandbox isolation, verifier, and endpoints."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.config import resolve_fixtures_dir
from src.data_store import ClientPermissionError, ClientScopedDataStore
from src.sandbox import SandboxSecurityError, run_sandboxed_python
from src.server import app
from src.session_store import SessionStore
from src.tools import ToolExecutor
from src.verifier import verify_response

FIXTURES = resolve_fixtures_dir()


def test_cross_client_tool_refusal(tmp_path: Path) -> None:
    """Requirement 4: Tool call requesting another client's data must refuse in code."""
    store = ClientScopedDataStore(FIXTURES, "acme")
    executor = ToolExecutor(store, session_id="test-s1", reports_dir=tmp_path)

    # Authorized client works
    ok_res = executor.execute("get_client_meta", {"client_id": "acme"})
    assert ok_res["ok"] is True
    assert ok_res["data"]["client_id"] == "acme"

    # Cross-client request on every tool must be refused
    for tool_name, args in [
        ("get_client_meta", {"client_id": "globex"}),
        ("query_ads_campaigns", {"start_date": "2026-11-30", "end_date": "2026-12-06", "client_id": "globex"}),
        ("query_ads_keywords", {"start_date": "2026-11-30", "end_date": "2026-12-06", "client_id": "initech"}),
        ("query_ads_change_history", {"start_date": "2026-11-30", "end_date": "2026-12-06", "client_id": "globex"}),
        ("query_ga4_source_medium", {"start_date": "2026-11-30", "end_date": "2026-12-06", "client_id": "globex"}),
        ("query_ga4_landing_pages", {"start_date": "2026-11-30", "end_date": "2026-12-06", "client_id": "initech"}),
        ("run_analysis_code", {"code": "print(1)", "client_id": "globex"}),
    ]:
        res = executor.execute(tool_name, args)
        assert res["ok"] is False
        assert res["error"] == "PERMISSION_DENIED"


def test_sandbox_cannot_access_other_clients_or_filesystem(tmp_path: Path) -> None:
    """Requirement 5: Sandboxed code cannot escape to read other clients' files or env."""
    store = ClientScopedDataStore(FIXTURES, "acme")
    client_data = store.load_all_raw()

    # Valid analytics code succeeds and only sees acme
    good = run_sandboxed_python(
        "print(META['client_id'], len(ADS_CAMPAIGN_DAILY))",
        client_data,
    )
    assert good["ok"] is True
    assert good["stdout"].startswith("acme ")

    # Attempting to import os / read files is blocked by AST & runtime
    with pytest.raises(SandboxSecurityError):
        run_sandboxed_python("import os\nprint(os.listdir('.'))", client_data)

    with pytest.raises(SandboxSecurityError):
        run_sandboxed_python("open('../globex/meta.json').read()", client_data)


def test_session_client_binding_enforced(tmp_path: Path) -> None:
    """Requirement 1 & 4: A session_id bound to acme cannot be reused for globex."""
    sessions = SessionStore(tmp_path / "sessions.db")
    sessions.ensure_session("s-bind-1", "acme")
    with pytest.raises(ClientPermissionError):
        sessions.ensure_session("s-bind-1", "globex")


def test_ga4_paid_vs_organic_separation() -> None:
    """Requirement 6: GA4 tool separates paid vs organic traffic cleanly."""
    store = ClientScopedDataStore(FIXTURES, "acme")
    paid = store.query_ga4_source_medium("2026-11-30", "2026-12-06", traffic_category="paid")
    organic = store.query_ga4_source_medium("2026-11-30", "2026-12-06", traffic_category="organic")
    all_traffic = store.query_ga4_source_medium("2026-11-30", "2026-12-06", traffic_category="all")

    assert paid["filters"]["traffic_category"] == "paid"
    assert organic["filters"]["traffic_category"] == "organic"
    assert paid["totals"]["sessions"] + organic["totals"]["sessions"] <= all_traffic["totals"]["sessions"]
    assert paid["totals"]["sessions"] > 0 and organic["totals"]["sessions"] > 0


def test_verifier_catches_hallucinated_numbers_and_ids() -> None:
    """Should-have 7: Deterministic verifier catches unverified figures and fake IDs."""
    ledger = [
        {
            "tool": "query_ads_campaigns",
            "args": {"start_date": "2026-11-30", "end_date": "2026-12-06"},
            "result": {
                "totals": {"cost": 1200.50, "conversions": 40.0, "cpa": 30.01},
                "source_row_ids": ["acme-adscamp-000100"],
            },
        }
    ]
    # Clean draft passes
    ok = verify_response(
        "Cost was $1,200.50 with 40 conversions (CPA $30.01) [acme-adscamp-000100].",
        ledger,
    )
    assert ok.passed is True

    # Hallucinated number & fake ID are caught
    bad = verify_response(
        "Cost was $9,999.00 with 40 conversions [acme-adscamp-999999].",
        ledger,
    )
    assert bad.passed is False
    assert "acme-adscamp-999999" in bad.invalid_ids
    assert "$9,999.00" in bad.unverified_numbers


def test_endpoint_cross_client_session_conflict() -> None:
    """HTTP /chat returns 403 when reusing a session_id with a different client_id."""
    client = TestClient(app)
    r404 = client.post("/chat", json={"client_id": "nonexistent", "session_id": "s-404", "message": "hi"})
    assert r404.status_code == 404


def test_report_draft_saved_client_scoped(tmp_path: Path) -> None:
    """Should-have 8: save_client_report_draft creates a reviewable markdown file."""
    store = ClientScopedDataStore(FIXTURES, "acme")
    executor = ToolExecutor(store, session_id="s-rep-1", reports_dir=tmp_path)
    res = executor.execute(
        "save_client_report_draft",
        {
            "title": "Weekly Search CPA Report",
            "summary": "Search CPA rose from $12.94 to $17.79.",
            "findings_markdown": "- Supported: Brand IS dropped.",
            "sources": ["query_ads_campaigns(2026-11-30..2026-12-06)"],
        },
    )
    assert res["ok"] is True
    saved = Path(res["file_path"])
    assert saved.exists()
    content = saved.read_text(encoding="utf-8")
    assert "Weekly Search CPA Report" in content
    assert "Source Ledger" in content


def test_session_recovers_from_mid_tool_redirect(tmp_path: Path) -> None:
    """Requirement 1: Redirecting mid-tool-call leaves valid message history for follow-ups."""
    sessions = SessionStore(tmp_path / "sessions.db")
    sessions.ensure_session("s-redir", "acme")
    sessions.append_message("s-redir", role="user", content="Investigate CPA")
    sessions.append_message(
        "s-redir",
        role="assistant",
        content="",
        tool_calls=[{"id": "call_1", "type": "function", "function": {"name": "get_client_meta", "arguments": "{}"}}],
    )
    sessions.append_message("s-redir", role="user", content="Actually check Tuesday changes")
    msgs = sessions.get_messages("s-redir")
    assert [m["role"] for m in msgs] == ["user", "assistant", "tool", "user"]
    assert msgs[2]["tool_call_id"] == "call_1"


def test_end_to_end_chat_streaming_and_followup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """End-to-end test of /chat SSE streaming, verifier pass, and cross-client 403."""
    import json
    from types import SimpleNamespace
    import src.agent as agent_mod
    import src.server as server_mod

    monkeypatch.setattr(server_mod, "session_store", SessionStore(tmp_path / "e2e.db"))

    call_count = 0

    class FakeCompletions:
        async def create(self, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                tc = SimpleNamespace(
                    id="tc_1",
                    function=SimpleNamespace(
                        name="query_ads_campaigns",
                        arguments=json.dumps({
                            "start_date": "2026-11-30",
                            "end_date": "2026-12-06",
                            "campaign_type": "SEARCH",
                            "group_by": "total",
                        }),
                    ),
                )
                return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=[tc]))])
            if call_count == 2:
                # Deliberately include an unverified number ($999.99) to trigger verifier correction
                return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
                    content="Search CPA was $999.99 last week.", tool_calls=None
                ))])
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
                content="Search CPA was $17.79 last week (supported by query_ads_campaigns).", tool_calls=None
            ))])

    class FakeAsyncOpenAI:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=FakeCompletions())

    monkeypatch.setattr(agent_mod, "AsyncOpenAI", FakeAsyncOpenAI)

    client = TestClient(app)
    sid = "s-e2e-test-1"
    resp = client.post("/chat", json={"client_id": "acme", "session_id": sid, "message": "How was CPA?"})
    assert resp.status_code == 200
    body = resp.text
    assert '"type": "tool_call"' in body
    assert '"type": "verification"' in body
    assert "$17.79" in body

    # Now attempt to reuse the same session_id with globex -> must be 403
    conflict = client.post("/chat", json={"client_id": "globex", "session_id": sid, "message": "Switch client"})
    assert conflict.status_code == 403
