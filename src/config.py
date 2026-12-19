"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()


PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent


def _has_client_dirs(path: Path) -> bool:
    if not path.is_dir():
        return False
    return any((child / "meta.json").is_file() for child in path.iterdir() if child.is_dir())


def resolve_fixtures_dir() -> Path:
    """Resolve FIXTURES_DIR, handling relative paths and nested fixtures/fixtures."""
    raw = os.getenv("FIXTURES_DIR")
    candidates: list[Path] = []
    if raw:
        p = Path(raw)
        candidates.append(p.resolve())
        if not p.is_absolute():
            candidates.append((PROJECT_ROOT / p).resolve())
    else:
        candidates.append((PROJECT_ROOT / "fixtures").resolve())
        candidates.append(Path("./fixtures").resolve())

    for cand in candidates:
        if _has_client_dirs(cand):
            return cand
        nested = cand / "fixtures"
        if _has_client_dirs(nested):
            return nested

    return candidates[0]


LLM_BASE_URL: str = os.getenv("LLM_BASE_URL", "https://litellm.internal.getspike.co")
LLM_API_KEY: str = os.getenv("LLM_API_KEY", "")
LLM_MODEL: str = os.getenv("LLM_MODEL", "gpt-4.1-mini")
FIXTURES_DIR: Path = resolve_fixtures_dir()
PORT: int = int(os.getenv("PORT", "8080"))
SESSIONS_DB: Path = Path(os.getenv("SESSIONS_DB", "./data/sessions.db")).resolve()
REPORTS_DIR: Path = Path(os.getenv("REPORTS_DIR", "./reports")).resolve()
