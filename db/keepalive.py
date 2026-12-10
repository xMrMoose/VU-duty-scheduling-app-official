"""Keep the free Supabase project from pausing: run one small read-only query.

Supabase pauses free projects after about a week without activity. The GitHub Actions job in
.github/workflows/keepalive.yml runs this every 3 days with the DATABASE_URL repository secret. It reads the number of
staffs and prints only that, never the connection string.

Run by hand from the app folder:  python db/keepalive.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import psycopg


def main() -> None:
    url = os.getenv("DATABASE_URL")
    if not url:
        env = Path(__file__).resolve().parents[1] / ".env"
        if env.exists():
            from dotenv import load_dotenv
            load_dotenv(env)
            url = os.getenv("DATABASE_URL")
    if not url:
        sys.exit("DATABASE_URL is not set. In GitHub: Settings > Secrets and variables > Actions > New repository "
                 "secret, named DATABASE_URL.")
    try:
        with psycopg.connect(url, connect_timeout=20, prepare_threshold=None) as conn:
            n = conn.execute("select count(*) from duty.staffs").fetchone()[0]
    except psycopg.Error as e:
        # Print only the error's class, since some messages can include the host name.
        sys.exit(f"Could not reach the database ({type(e).__name__}).")
    print(f"Supabase is awake: {n} staffs.")


if __name__ == "__main__":
    main()
