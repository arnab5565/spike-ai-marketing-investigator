"""FastAPI server exposing POST /chat (streaming) and the Web UI."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel

from src.agent import SessionCoordinator, run_chat_turn
from src.config import FIXTURES_DIR, PORT, REPORTS_DIR, SESSIONS_DB
from src.data_store import ClientPermissionError
from src.session_store import SessionStore

app = FastAPI(title="Spike AI Marketing Analytics Agent", version="1.0.0")

session_store = SessionStore(SESSIONS_DB)
coordinator = SessionCoordinator()
STATIC_DIR = Path(__file__).parent / "static"


class ChatRequest(BaseModel):
    client_id: str
    session_id: str
    message: str


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/clients")
def list_clients() -> dict[str, list[str]]:
    if not FIXTURES_DIR.is_dir():
        return {"clients": []}
    clients = sorted(
        d.name for d in FIXTURES_DIR.iterdir()
        if d.is_dir() and (d / "meta.json").is_file()
    )
    return {"clients": clients}


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/favicon.ico")
def favicon() -> Response:
    return Response(status_code=204)


@app.get("/sessions/{session_id}")
def get_session(session_id: str) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "messages": session_store.get_messages(session_id),
        "tool_ledger_count": len(session_store.get_ledger(session_id)),
    }


@app.post("/chat")
async def chat(req: ChatRequest) -> StreamingResponse:
    # Enforce session->client binding before starting the stream
    try:
        session_store.ensure_session(req.session_id, req.client_id)
    except ClientPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    client_dir = (FIXTURES_DIR / req.client_id).resolve()
    if FIXTURES_DIR not in client_dir.parents or not client_dir.is_dir():
        raise HTTPException(
            status_code=404,
            detail=f"Unknown client_id: '{req.client_id}' (looked in {FIXTURES_DIR})",
        )

    async def event_stream():
        async for chunk in run_chat_turn(
            client_id=req.client_id,
            session_id=req.session_id,
            user_message=req.message,
            session_store=session_store,
            coordinator=coordinator,
            fixtures_dir=FIXTURES_DIR,
            reports_dir=REPORTS_DIR,
        ):
            yield chunk

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("src.server:app", host="0.0.0.0", port=PORT, reload=False)
