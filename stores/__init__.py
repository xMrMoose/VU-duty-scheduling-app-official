"""The app's data store: Supabase Postgres when DATABASE_URL is set, otherwise in memory (lost on restart).

DATABASE_URL comes from the environment: a Connect Cloud secret variable when deployed, or the .env file in the app
folder locally (gitignored). It is never printed or logged.
"""
from __future__ import annotations

import os
from pathlib import Path

from .base import (CAMPUS, DEMO_STAFF_SIZE, DEMO_TEAM, EXTRA_WEEKEND, HALL_CAL, MONTHS, BaseStore, demo_roster, month_label,
                   prev_ym)
from .memory import MemoryStore

APP_DIR = Path(__file__).resolve().parents[1]
DEMO_PUBLISHED = ("2026-09", "2026-10")   # published at setup, so November shows carry-forward


def database_url() -> str | None:
    url = os.getenv("DATABASE_URL")
    if not url and (APP_DIR / ".env").exists():
        from dotenv import load_dotenv
        load_dotenv(APP_DIR / ".env")
        url = os.getenv("DATABASE_URL")
    return url or None


def publish_demo_months(store: BaseStore) -> None:
    """Publish the demo staff's first months if they aren't published yet (never replaces a published month)."""
    team = store.team(DEMO_TEAM)
    for ym in DEMO_PUBLISHED:
        if store.published(team, ym) is None:
            store.publish(store.run(team, ym))


def make_store() -> BaseStore:
    url = database_url()
    if url:
        from .postgres import PostgresStore
        return PostgresStore(url)
    store = MemoryStore()
    publish_demo_months(store)
    return store


__all__ = ["CAMPUS", "DEMO_STAFF_SIZE", "DEMO_TEAM", "EXTRA_WEEKEND", "HALL_CAL", "MONTHS", "BaseStore", "MemoryStore",
           "demo_roster", "make_store", "month_label", "prev_ym", "publish_demo_months", "database_url"]
