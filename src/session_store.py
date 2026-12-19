"""SQLite-backed durable session store for chat history, client binding, and tool ledger."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.data_store import ClientPermissionError


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class SessionStore:
    """Persists chat sessions, messages, and tool outputs in SQLite."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY,
                    client_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT,
                    tool_calls_json TEXT,
                    tool_call_id TEXT,
                    name TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tool_ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    args_json TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    def ensure_session(self, session_id: str, client_id: str) -> None:
        """Bind session_id to client_id, or verify existing binding matches."""
        now = _utc_now()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT client_id FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
            if row is not None:
                if row["client_id"] != client_id:
                    raise ClientPermissionError(
                        f"Session '{session_id}' is bound to client '{row['client_id']}', "
                        f"cannot access as '{client_id}'."
                    )
                conn.execute(
                    "UPDATE sessions SET updated_at = ? WHERE session_id = ?",
                    (now, session_id),
                )
            else:
                conn.execute(
                    "INSERT INTO sessions (session_id, client_id, created_at, updated_at) VALUES (?, ?, ?, ?)",
                    (session_id, client_id, now, now),
                )

    def append_message(
        self,
        session_id: str,
        role: str,
        content: str | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
        tool_call_id: str | None = None,
        name: str | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO messages (session_id, role, content, tool_calls_json, tool_call_id, name, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    role,
                    content,
                    json.dumps(tool_calls) if tool_calls is not None else None,
                    tool_call_id,
                    name,
                    _utc_now(),
                ),
            )

    def get_messages(self, session_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT role, content, tool_calls_json, tool_call_id, name FROM messages WHERE session_id = ? ORDER BY id ASC",
                (session_id,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        pending_tool_ids: list[str] = []
        for r in rows:
            msg: dict[str, Any] = {"role": r["role"]}
            if r["content"] is not None:
                msg["content"] = r["content"]
            if r["tool_calls_json"] is not None:
                msg["tool_calls"] = json.loads(r["tool_calls_json"])
            if r["tool_call_id"] is not None:
                msg["tool_call_id"] = r["tool_call_id"]
            if r["name"] is not None:
                msg["name"] = r["name"]

            # If a previous turn was redirected mid-tool-call, close any dangling tool_call_ids
            # before a new user/assistant message so OpenAI/LiteLLM never rejects the history.
            if pending_tool_ids and msg["role"] != "tool":
                for tid in pending_tool_ids:
                    out.append({
                        "role": "tool",
                        "tool_call_id": tid,
                        "content": json.dumps({"ok": False, "error": "REDIRECTED_BY_FOLLOWUP"}),
                    })
                pending_tool_ids = []

            if msg["role"] == "assistant" and msg.get("tool_calls"):
                pending_tool_ids = [tc["id"] for tc in msg["tool_calls"] if "id" in tc]
            elif msg["role"] == "tool" and msg.get("tool_call_id") in pending_tool_ids:
                pending_tool_ids.remove(msg["tool_call_id"])

            out.append(msg)

        for tid in pending_tool_ids:
            out.append({
                "role": "tool",
                "tool_call_id": tid,
                "content": json.dumps({"ok": False, "error": "REDIRECTED_BY_FOLLOWUP"}),
            })
        return out

    def append_ledger(
        self, session_id: str, tool_name: str, args: dict[str, Any], result: dict[str, Any]
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO tool_ledger (session_id, tool_name, args_json, result_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (session_id, tool_name, json.dumps(args), json.dumps(result), _utc_now()),
            )

    def get_ledger(self, session_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT tool_name, args_json, result_json FROM tool_ledger WHERE session_id = ? ORDER BY id ASC",
                (session_id,),
            ).fetchall()
        return [
            {
                "tool": r["tool_name"],
                "args": json.loads(r["args_json"]),
                "result": json.loads(r["result_json"]),
            }
            for r in rows
        ]
