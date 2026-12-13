"""Central settings, read once from environment variables / a `.env` file.

Every other module asks this file for settings instead of reading
environment variables itself, so there is exactly one place to look.

On Streamlit Community Cloud, top-level entries in the app's "Secrets"
are also exposed as environment variables, so the same code works there.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

# Repo root = the folder that contains the `magnus_pulse/` package.
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Load `.env` from the repo root if it exists (it is git-ignored).
load_dotenv(PROJECT_ROOT / ".env")

# --- Database -----------------------------------------------------------------
# Default database: a SQLite file inside `storage/`.
# We build an absolute path so the app works no matter which folder
# you start it from.
DEFAULT_SQLITE_PATH = PROJECT_ROOT / "storage" / "magnus_pulse.db"
DEFAULT_DATABASE_URL = f"sqlite:///{DEFAULT_SQLITE_PATH.as_posix()}"

# --- Query safety ---------------------------------------------------------------
MAX_RESULT_ROWS = 500  # the SQL guard adds/caps LIMIT at this
QUERY_TIMEOUT_SECONDS = 5  # a query running longer than this is stopped

# --- LLM ------------------------------------------------------------------------
# Model names change often; override them in `.env` without touching code.
DEFAULT_MODELS = {
    "gemini": "gemini-3.8-flash",
    "groq": "openai/gpt-oss-120b",
}


def get_database_url() -> str:
    """Return the database URL from the environment, or the SQLite default."""
    return os.getenv("DATABASE_URL") or DEFAULT_DATABASE_URL


def get_daily_question_limit() -> int:
    """AI requests allowed per day for the whole app (protects the free quota on the public demo)."""
    return int(os.getenv("DAILY_QUESTION_LIMIT") or 300)


def get_llm_provider_name() -> str:
    """Which LLM provider to use: 'gemini' (default) or 'groq'."""
    return (os.getenv("LLM_PROVIDER") or "gemini").strip().lower()


def get_api_key(provider: str) -> str | None:
    """API key for a provider, e.g. GEMINI_API_KEY for 'gemini'."""
    return os.getenv(f"{provider.upper()}_API_KEY") or None


def get_model_name(provider: str) -> str:
    """Model for a provider, e.g. GEMINI_MODEL, falling back to DEFAULT_MODELS."""
    return os.getenv(f"{provider.upper()}_MODEL") or DEFAULT_MODELS[provider]
