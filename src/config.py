"""Configuration, read once from .env. No secret is ever written to source."""
from __future__ import annotations

import os
import pathlib
from dataclasses import dataclass

from dotenv import load_dotenv

ROOT = pathlib.Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")


def _req(name: str) -> str:
    v = os.environ.get(name, "").strip()
    if not v:
        raise RuntimeError(
            f"{name} is not set. Copy .env.example to .env and fill it in - "
            f"docs/SETUP.md has the steps."
        )
    return v


@dataclass(frozen=True)
class Settings:
    db_url: str
    supabase_url: str
    supabase_anon_key: str
    google_sa_json: str
    sheet_id: str
    sheet_tab: str
    gemini_api_key: str
    gemini_model: str
    gemini_embed_model: str
    embed_dim: int

    @property
    def auth_base(self) -> str:
        return self.supabase_url.rstrip("/") + "/auth/v1"


def load() -> Settings:
    return Settings(
        db_url=_req("SUPABASE_DB_URL"),
        supabase_url=os.environ.get("SUPABASE_URL", ""),
        supabase_anon_key=os.environ.get("SUPABASE_ANON_KEY", ""),
        google_sa_json=os.environ.get("GOOGLE_SA_JSON", ""),
        sheet_id=os.environ.get("SHEET_ID", ""),
        sheet_tab=os.environ.get("SHEET_TAB", "Account Tracker"),
        gemini_api_key=os.environ.get("GEMINI_API_KEY", ""),
        gemini_model=os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        gemini_embed_model=os.environ.get("GEMINI_EMBED_MODEL", "gemini-embedding-001"),
        embed_dim=int(os.environ.get("EMBED_DIM", "3072")),
    )


settings = load() if os.environ.get("SUPABASE_DB_URL") else None
