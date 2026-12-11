"""Sign-in, accounts and invite links. See accounts/service.py."""
from __future__ import annotations

import os

from .auth import AuthError, FakeAuth, PasswordNotSaved, SupabaseAuth
from .service import AccountService, Identity


def supabase_settings() -> tuple[str, str] | None:
    """SUPABASE_URL and SUPABASE_SECRET_KEY from the environment or .env (stores.database_url loads .env)."""
    from stores import database_url
    database_url()                                   # loads .env into the environment if present
    url, key = os.getenv("SUPABASE_URL"), os.getenv("SUPABASE_SECRET_KEY")
    return (url, key) if url and key else None


def make_auth():
    """Supabase Auth when configured. With a database but no Supabase keys, refuse to start rather than run the
    live app without sign-in. With neither (local runs and tests), return None: the app runs in local demo mode."""
    from stores import database_url
    settings = supabase_settings()
    if settings:
        return SupabaseAuth(*settings)
    if database_url():
        raise RuntimeError("DATABASE_URL is set but SUPABASE_URL or SUPABASE_SECRET_KEY is missing. "
                           "Sign-in can't work, so the app won't start. Add both (see db/README.md).")
    return None


__all__ = ["AccountService", "AuthError", "FakeAuth", "Identity", "PasswordNotSaved", "SupabaseAuth",
 "make_auth", "supabase_settings"]
