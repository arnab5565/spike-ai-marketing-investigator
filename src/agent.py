"""Streaming marketing analytics investigation agent with verification and cancellation."""

from __future__ import annotations

import asyncio
import json
import random
from pathlib import Path
from typing import Any, AsyncGenerator

from openai import AsyncOpenAI, RateLimitError

from src.config import FIXTURES_DIR, LLM_API_KEY, LLM_BASE_URL, LLM_MODEL, REPORTS_DIR
from src.data_store import ClientScopedDataStore
from src.session_store import SessionStore
from src.tools import TOOL_DEFINITIONS, ToolExecutor
from src.verifier import verify_response

SYSTEM_PROMPT = """You are a rigorous marketing analytics investigator for an agency.
You answer account managers' questions about a single authorized client using Google Ads and GA4 tools, plus an isolated Python analysis sandbox (`run_analysis_code`).

STRICT RULES (trust, accuracy, and verifiability):
1. CLIENT SCOPE: You are strictly scoped to the current session's `client_id`. If the user asks for another client's data, call the tool or refuse immediately—never fabricate or guess cross-client data.
2. NO MENTAL MATH: Never perform arithmetic in your head (no mental sums, differences, percentages, CPA ratios, or decompositions). Every single figure, delta, percentage change, and driver contribution MUST come from a tool output or `run_analysis_code` stdout.
3. DATE CONVENTIONS: Always call `get_client_meta` first if you don't already have the client's `data_start` and `data_end`. Weeks run Monday to Sunday. Compute "last week" as the final 7-day window ending on `data_end` (`data_end - 6 days` through `data_end`) and "the week before" as the 7 days immediately preceding it (for example, if `data_end` is `2026-12-06`, last week is `2026-11-30` to `2026-12-06` and the week before is `2026-11-23` to `2026-11-29`). Always state the exact comparison periods.
4. VERIFIABLE CITATIONS: Every material finding must cite:
   - The comparison period
   - Exact figures matching tool/code output
   - The source record (`tool` name, query parameters/filters, and specific `row_id`s or `change_event_id`s, or the exact `run_analysis_code` snippet/output).
5. HONEST ABOUT CAUSES & ADDITIVITY:
   - Quantify how much each driver contributed to a metric change (e.g., CPA or conversion change by campaign, keyword, or device) and show that the contributions add up to the total change (state any unexplained remainder explicitly).
   - Label every suspected cause explicitly as **supported**, **ruled out**, or **cannot be determined**, with the exact evidence for that label.
   - "Cannot be determined" is a valid and expected answer when the data does not establish a cause. Never invent explanations like "probably seasonality" without evidence.
6. PAID VS ORGANIC & DATA GAPS:
   - Always separate paid traffic (`traffic_category="paid"` or `"google_ads"`) from organic/other traffic in GA4 before comparing or aggregating against Google Ads, and state which filters were applied.
   - Flag any data gaps or discrepancies (e.g., Google Ads conversions vs GA4 key_event_conversions disagreeing, or a metric shift overlapping with a tracking/tag edit in change history).
7. PUBLIC CONTEXT: If you use `web_search` for external context (e.g., platform outages, holidays, competitor promos), keep it in a clearly separated section from the client's own data.
8. REPORT DRAFTS: When asked to draft a client report explanation, use `save_client_report_draft` to save a reviewable markdown file with a short summary and full source list.
9. SANDBOX RULES: In `run_analysis_code`, only Python standard library modules (`math`, `statistics`, `collections`, `datetime`, `itertools`, `functools`, `decimal`, `json`, `re`) are allowed (NO `pandas` or `numpy`). `ADS_CAMPAIGN_DAILY`, `ADS_KEYWORD_DAILY`, `ADS_CHANGE_HISTORY`, `GA4_SOURCE_MEDIUM`, and `GA4_LANDING_PAGE` are `list[dict]`.

Be thorough, concise, and structured. Use `run_analysis_code` to compute exact breakdowns, driver contributions, and cross-checks in 1-2 clean scripts rather than many redundant calls.
"""


class SessionCoordinator:
    """Tracks active per-session cancellation events so follow-ups can redirect work in progress."""

    def __init__(self) -> None:
        self._active: dict[str, asyncio.Event] = {}

    def start_turn(self, session_id: str) -> asyncio.Event:
        prev = self._active.get(session_id)
        if prev is not None:
            prev.set()
        ev = asyncio.Event()
        self._active[session_id] = ev
        return ev

    def finish_turn(self, session_id: str, ev: asyncio.Event) -> None:
        if self._active.get(session_id) is ev:
            self._active.pop(session_id, None)


def _serialize_tool_call(tc: Any) -> dict[str, Any]:
    """Serialize an OpenAI/LiteLLM tool_call, preserving any provider extra fields."""
    if hasattr(tc, "model_dump"):
        return tc.model_dump(exclude_none=True)
    return {
        "id": tc.id,
        "type": "function",
        "function": {
            "name": tc.function.name,
            "arguments": tc.function.arguments,
        },
    }


def _sse(event_type: str, payload: dict[str, Any]) -> str:
    data = {"type": event_type, **payload}
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


async def _call_llm_with_backoff(
    client: AsyncOpenAI,
    messages: list[dict[str, Any]],
    model: str,
    cancel_event: asyncio.Event,
) -> Any:
    """Call chat.completions.create with exponential backoff on 429 rate limits."""
    delay = 3.0
    for attempt in range(5):
        if cancel_event.is_set():
            raise asyncio.CancelledError("Turn redirected by newer message.")
        try:
            return await client.chat.completions.create(
                model=model,
                messages=messages,
                tools=TOOL_DEFINITIONS,
                tool_choice="auto",
                temperature=0.1,
            )
        except RateLimitError:
            if attempt == 4:
                raise
            jitter = random.uniform(0.2, 1.0)
            await asyncio.sleep(delay + jitter)
            delay = min(delay * 2, 30.0)


async def run_chat_turn(
    client_id: str,
    session_id: str,
    user_message: str,
    session_store: SessionStore,
    coordinator: SessionCoordinator,
    fixtures_dir: Path = FIXTURES_DIR,
    reports_dir: Path = REPORTS_DIR,
    max_tool_rounds: int = 8,
) -> AsyncGenerator[str, None]:
    """Run one conversational turn, yielding SSE events as the agent investigates and verifies."""
    cancel_event = coordinator.start_turn(session_id)
    try:
        session_store.ensure_session(session_id, client_id)
        data_store = ClientScopedDataStore(fixtures_dir, client_id)
        executor = ToolExecutor(data_store, session_id, reports_dir)

        yield _sse("status", {"message": f"Session {session_id} scoped to client '{client_id}'."})

        # Persist user message immediately so even if redirected, context is saved
        session_store.append_message(session_id, role="user", content=user_message)

        history = session_store.get_messages(session_id)
        prior_ledger = session_store.get_ledger(session_id)

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            *history,
        ]

        llm_client = AsyncOpenAI(base_url=LLM_BASE_URL, api_key=LLM_API_KEY)
        draft_text = ""

        for round_idx in range(max_tool_rounds):
            if cancel_event.is_set():
                yield _sse("status", {"message": "Turn cancelled/redirected by new message."})
                return

            yield _sse("status", {"message": f"Thinking (step {round_idx + 1})..."})
            resp = await _call_llm_with_backoff(llm_client, messages, LLM_MODEL, cancel_event)
            choice = resp.choices[0].message

            if choice.tool_calls:
                assistant_tool_calls = [_serialize_tool_call(tc) for tc in choice.tool_calls]
                assistant_msg = {
                    "role": "assistant",
                    "content": choice.content or "",
                    "tool_calls": assistant_tool_calls,
                }
                messages.append(assistant_msg)
                session_store.append_message(
                    session_id,
                    role="assistant",
                    content=choice.content or "",
                    tool_calls=assistant_tool_calls,
                )

                for tc in choice.tool_calls:
                    if cancel_event.is_set():
                        yield _sse("status", {"message": "Turn cancelled/redirected mid-tool."})
                        return

                    fn_name = tc.function.name
                    try:
                        fn_args = json.loads(tc.function.arguments or "{}")
                    except json.JSONDecodeError:
                        fn_args = {}

                    yield _sse("tool_call", {"tool": fn_name, "args": fn_args})
                    result = executor.execute(fn_name, fn_args)
                    session_store.append_ledger(session_id, fn_name, fn_args, result)

                    yield _sse(
                        "tool_result",
                        {
                            "tool": fn_name,
                            "ok": result.get("ok", True),
                            "error": result.get("error"),
                        },
                    )

                    tool_msg = {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": fn_name,
                        "content": json.dumps(result, ensure_ascii=False),
                    }
                    messages.append(tool_msg)
                    session_store.append_message(
                        session_id,
                        role="tool",
                        content=tool_msg["content"],
                        tool_call_id=tc.id,
                        name=fn_name,
                    )
            else:
                draft_text = choice.content or ""
                break

        # Deterministic verification pass before emitting final answer
        combined_ledger = prior_ledger + executor.ledger
        yield _sse("status", {"message": "Verifying figures and source citations..."})
        v_result = verify_response(draft_text, combined_ledger)
        yield _sse("verification", v_result.to_dict())

        if not v_result.passed and not cancel_event.is_set():
            yield _sse(
                "status",
                {
                    "message": (
                        "Verifier flagged unverified figures/IDs; running one correction pass..."
                    )
                },
            )
            correction_prompt = (
                "VERIFICATION CHECK FAILED. Before replying, fix the following issues:\n"
                + "\n".join(f"- {n}" for n in v_result.notes)
                + "\nEither run `run_analysis_code` to compute/verify those exact numbers or "
                "update your draft so every figure and ID matches tool outputs exactly."
            )
            messages.append({"role": "assistant", "content": draft_text})
            messages.append({"role": "user", "content": correction_prompt})

            for _ in range(2):
                resp2 = await _call_llm_with_backoff(llm_client, messages, LLM_MODEL, cancel_event)
                c2 = resp2.choices[0].message
                if c2.tool_calls:
                    tcs = [_serialize_tool_call(tc) for tc in c2.tool_calls]
                    messages.append({"role": "assistant", "content": c2.content or "", "tool_calls": tcs})
                    for tc in c2.tool_calls:
                        fn_args = json.loads(tc.function.arguments or "{}")
                        yield _sse("tool_call", {"tool": tc.function.name, "args": fn_args})
                        res = executor.execute(tc.function.name, fn_args)
                        session_store.append_ledger(session_id, tc.function.name, fn_args, res)
                        yield _sse("tool_result", {"tool": tc.function.name, "ok": res.get("ok", True)})
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "name": tc.function.name,
                            "content": json.dumps(res, ensure_ascii=False),
                        })
                else:
                    draft_text = c2.content or draft_text
                    break

            combined_ledger = prior_ledger + executor.ledger
            v_result2 = verify_response(draft_text, combined_ledger)
            yield _sse("verification", v_result2.to_dict())

        session_store.append_message(session_id, role="assistant", content=draft_text)

        # Stream the verified answer in chunks
        chunk_size = 120
        for i in range(0, len(draft_text), chunk_size):
            if cancel_event.is_set():
                return
            yield _sse("delta", {"content": draft_text[i : i + chunk_size]})
            await asyncio.sleep(0.005)

        yield _sse("done", {"session_id": session_id, "client_id": client_id})
    except asyncio.CancelledError:
        yield _sse("status", {"message": "Turn redirected by newer request."})
    except Exception as exc:
        yield _sse("error", {"message": f"{type(exc).__name__}: {exc}"})
    finally:
        coordinator.finish_turn(session_id, cancel_event)
