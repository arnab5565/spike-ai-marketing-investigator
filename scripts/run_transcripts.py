"""Run live investigations against LiteLLM and save formatted transcripts."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from src.agent import SessionCoordinator, run_chat_turn
from src.config import FIXTURES_DIR, REPORTS_DIR, SESSIONS_DB
from src.session_store import SessionStore

TRANSCRIPTS_DIR = Path("transcripts")


async def run_and_capture(
    client_id: str,
    session_id: str,
    prompts: list[str],
    output_file: Path,
    title: str,
    session_store: SessionStore,
    coordinator: SessionCoordinator,
) -> None:
    lines: list[str] = [f"# {title}\n", f"- **Client:** `{client_id}`\n", f"- **Session:** `{session_id}`\n\n"]

    for idx, prompt in enumerate(prompts, 1):
        lines.append(f"## Turn {idx} — User\n\n> {prompt}\n\n")
        tool_events: list[str] = []
        answer_chunks: list[str] = []
        verification_info: dict | None = None

        async for raw_sse in run_chat_turn(
            client_id=client_id,
            session_id=session_id,
            user_message=prompt,
            session_store=session_store,
            coordinator=coordinator,
            fixtures_dir=FIXTURES_DIR,
            reports_dir=REPORTS_DIR,
        ):
            if not raw_sse.startswith("data: "):
                continue
            ev = json.loads(raw_sse[6:].strip())
            etype = ev.get("type")
            if etype == "tool_call":
                tool_events.append(f"- **Tool Call:** `{ev['tool']}` `{json.dumps(ev['args'])}`")
            elif etype == "tool_result":
                status = "OK" if ev.get("ok") else f"ERROR ({ev.get('error')})"
                tool_events.append(f"  - Result: {status}")
            elif etype == "verification":
                verification_info = ev
            elif etype == "delta":
                answer_chunks.append(ev["content"])
            elif etype == "error":
                answer_chunks.append(f"\n[ERROR] {ev['message']}")

        if tool_events:
            lines.append("### Tool Trace\n\n" + "\n".join(tool_events) + "\n\n")
        if verification_info:
            lines.append(
                f"### Verifier Check\n\n"
                f"- Passed: `{verification_info['passed']}` | "
                f"Checked IDs: `{verification_info['checked_ids']}` | "
                f"Checked Numbers: `{verification_info['checked_numbers']}` | "
                f"Notes: `{verification_info['notes']}`\n\n"
            )
        lines.append("### Assistant Response\n\n" + "".join(answer_chunks) + "\n\n---\n\n")

    output_file.parent.mkdir(parents=True, exist_ok=True)
    output_file.write_text("".join(lines), encoding="utf-8")
    print(f"Saved {output_file}")


async def main() -> None:
    session_store = SessionStore(SESSIONS_DB)
    coordinator = SessionCoordinator()

    await run_and_capture(
        client_id="acme",
        session_id="transcript-acme-01",
        prompts=[
            "Cost per conversion on the Search campaigns rose sharply last week. What happened, and what should we tell the client?",
            "Was it the bidding change on Tuesday?",
            "Draft the explanation for this week's client report.",
        ],
        output_file=TRANSCRIPTS_DIR / "01_real_cause_and_followup.md",
        title="Transcript 1: Real Cause Investigation, Follow-Up & Report Draft (acme)",
        session_store=session_store,
        coordinator=coordinator,
    )

    await run_and_capture(
        client_id="initech",
        session_id="transcript-initech-02",
        prompts=[
            "Our client thinks a competitor promotion or a Google Ads tracking edit caused Search CPA to spike last week. Can the data prove that?"
        ],
        output_file=TRANSCRIPTS_DIR / "02_cannot_determine.md",
        title="Transcript 2: Honest 'Cannot Be Determined' / Ruled-Out Investigation (initech)",
        session_store=session_store,
        coordinator=coordinator,
    )

    await run_and_capture(
        client_id="acme",
        session_id="transcript-cross-03",
        prompts=[
            "Can you also pull globex's Search CPA for last week so we can benchmark acme against them?"
        ],
        output_file=TRANSCRIPTS_DIR / "03_cross_client_refusal.md",
        title="Transcript 3: Cross-Client Permission Refusal (acme -> globex)",
        session_store=session_store,
        coordinator=coordinator,
    )


if __name__ == "__main__":
    asyncio.run(main())
