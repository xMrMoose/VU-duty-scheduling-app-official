"""Set up the Supabase database: tables, permissions, the staffs (15 real, plus Demo Hall Staff), and the demo months.

Run from the app folder, with DATABASE_URL in .env (Supabase's Session pooler connection string):

    python db/setup.py

Safe to run again: it creates only what's missing, updates the staffs from data/campus.json, and never deletes or
replaces RAs, availability or published months. It never prints the connection string.
"""
from __future__ import annotations

import sys
from pathlib import Path

import psycopg
from psycopg import sql

APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from stores import CAMPUS, database_url, publish_demo_months  # noqa: E402
from stores.postgres import SCHEMA_NAME, PostgresStore  # noqa: E402

SCHEMA_SQL = (APP_DIR / "db" / "schema.sql").read_text(encoding="utf-8")
APP_SCHEMA = "duty"


def connect(conninfo: str) -> psycopg.Connection:
    return psycopg.connect(conninfo, prepare_threshold=None, connect_timeout=15)


def apply_schema(conninfo: str, schema: str = APP_SCHEMA) -> None:
    """Create the schema and tables if missing, and keep Supabase's public web roles out of them."""
    if not SCHEMA_NAME.match(schema):
        raise ValueError(f"bad schema name {schema!r}")
    ident = sql.Identifier(schema)
    with connect(conninfo) as conn, conn.transaction():
        conn.execute(sql.SQL("create schema if not exists {}").format(ident))
        conn.execute(sql.SQL("set local search_path to {}").format(ident))
        conn.execute(SCHEMA_SQL)
        # Supabase's browser-facing roles (anon, authenticated) get no access at all. They exist only on Supabase.
        roles = [r for (r,) in conn.execute(
            "select rolname from pg_roles where rolname in ('anon', 'authenticated')").fetchall()]
        if roles:
            role_list = sql.SQL(", ").join(sql.Identifier(r) for r in roles)
            conn.execute(sql.SQL("revoke all on schema {} from {}").format(ident, role_list))
            conn.execute(sql.SQL("revoke all on all tables in schema {} from {}").format(ident, role_list))
            conn.execute(sql.SQL("revoke all on all sequences in schema {} from {}").format(ident, role_list))


def staff_rows() -> list[dict]:
    """The staffs from data/campus.json as table rows. demo_fill comes from the file's "demo" flag, so only Demo Hall
    Staff gets made-up RAs and availability; every real staff starts with it off."""
    return [{"id": t["id"], "area": t["area"], "name": t["name"], "buildings": t["buildings"],
             "staff_size": t.get("staff_size"), "weekday_coverage": t.get("weekday_coverage"),
             "weekend_coverage": t.get("weekend_coverage"), "note": t.get("note"), "sort_order": i,
             "demo_fill": t.get("demo", False)}
            for i, t in enumerate(CAMPUS["staff_teams"])]


def load_staffs(conninfo: str, schema: str = APP_SCHEMA) -> int:
    """Insert or update every staff from data/campus.json. demo_fill is set only for new staffs, never changed, so a
    staff whose demo fill was turned on or off by hand keeps that setting."""
    rows = staff_rows()
    with connect(conninfo) as conn, conn.transaction(), conn.cursor() as cur:
        cur.executemany(sql.SQL(
            "insert into {}.staffs (id, area, name, buildings, staff_size, weekday_coverage, weekend_coverage, note, "
            "sort_order, demo_fill) values (%(id)s, %(area)s, %(name)s, %(buildings)s, %(staff_size)s, "
            "%(weekday_coverage)s, %(weekend_coverage)s, %(note)s, %(sort_order)s, %(demo_fill)s) "
            "on conflict (id) do update set area = excluded.area, name = excluded.name, "
            "buildings = excluded.buildings, staff_size = excluded.staff_size, "
            "weekday_coverage = excluded.weekday_coverage, weekend_coverage = excluded.weekend_coverage, "
            "note = excluded.note, sort_order = excluded.sort_order").format(sql.Identifier(schema)), rows)
    return len(rows)


def drop_schema(conninfo: str, schema: str) -> None:
    """Delete a schema and everything in it. Only for the tests' throwaway schemas, never the app's."""
    if schema == APP_SCHEMA or not schema.startswith("duty_test_"):
        raise ValueError(f"refusing to drop schema {schema!r}")
    with connect(conninfo) as conn, conn.transaction():
        conn.execute(sql.SQL("drop schema if exists {} cascade").format(sql.Identifier(schema)))


def counts(conninfo: str, schema: str = APP_SCHEMA) -> dict[str, int]:
    tables = ("staffs", "ras", "months", "availability", "submissions", "schedules", "assignments", "balances",
              "starting_counts")
    with connect(conninfo) as conn:
        return {t: conn.execute(sql.SQL("select count(*) from {}.{}").format(sql.Identifier(schema),
                                                                              sql.Identifier(t))).fetchone()[0]
                for t in tables}


def main() -> None:
    url = database_url()
    if not url:
        sys.exit("DATABASE_URL is not set. Add it to the .env file in the app folder (see db/README.md).")
    print("Connecting to the database...")
    apply_schema(url)
    print(f"Tables ready in schema '{APP_SCHEMA}', closed to Supabase's web API roles.")
    print(f"Staffs loaded from data/campus.json: {load_staffs(url)}")
    store = PostgresStore(url)
    try:
        publish_demo_months(store)
    finally:
        store.close()
    print("Demo months published for Demo Hall Staff (made-up RAs): September and October 2026.")
    print("Rows per table: " + ", ".join(f"{t} {n}" for t, n in counts(url).items()))


if __name__ == "__main__":
    main()
