"""Postgres store: keeps the app's data in Supabase, so it survives restarts and is shared by every app instance.

The app connects with DATABASE_URL (Supabase's Session pooler connection string), kept in .env locally and as a Connect
Cloud secret variable. The tables are in db/schema.sql. Every write that touches more than one row happens in a single
transaction, so it is saved completely or not at all.
"""
from __future__ import annotations

import re
import threading
import time
from datetime import date

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from .base import BaseStore, ym_dates

SCHEMA_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
TEAMS_CACHE_SECONDS = 60


# ---- JSON for the optimizer's result (dates become ISO strings) ----------------------------------------------------
def encode_result(result: dict) -> dict:
    out = dict(result)
    out["uncovered"] = {d.isoformat(): n for d, n in result.get("uncovered", {}).items()}
    out["diagnosis"] = [{**issue, "date": issue["date"].isoformat()} for issue in result.get("diagnosis", [])]
    out["stages"] = [list(s) for s in result.get("stages", [])]
    return out


def decode_result(data: dict) -> dict:
    out = dict(data)
    out["uncovered"] = {date.fromisoformat(d): n for d, n in data.get("uncovered", {}).items()}
    out["diagnosis"] = [{**issue, "date": date.fromisoformat(issue["date"])} for issue in data.get("diagnosis", [])]
    out["stages"] = [tuple(s) for s in data.get("stages", [])]
    return out


class PostgresStore(BaseStore):
    def __init__(self, conninfo: str, schema: str = "duty", max_connections: int = 5):
        if not SCHEMA_NAME.match(schema):
            raise ValueError(f"bad schema name {schema!r}")
        self.schema = schema
        # prepare_threshold=None: no server-side prepared statements, which Supabase's transaction pooler can't keep.
        # check: test each connection before use, since the pooler closes idle ones.
        self.pool = ConnectionPool(conninfo, min_size=1, max_size=max_connections, timeout=20, max_idle=300,
                                   kwargs={"prepare_threshold": None, "connect_timeout": 10},
                                   check=ConnectionPool.check_connection, name="duty-store", open=True)
        self._teams_cache: tuple[float, list[dict]] = (0.0, [])
        self._lock = threading.Lock()

    def close(self) -> None:
        self.pool.close()

    def _q(self, text: str) -> sql.Composed:
        """SQL with {s} replaced by the quoted schema name."""
        return sql.SQL(text).format(s=sql.Identifier(self.schema))

    # ---- staffs and rosters ------------------------------------------------------------------------------------
    def teams(self) -> list[dict]:
        with self._lock:
            fetched_at, teams = self._teams_cache
            if teams and time.monotonic() - fetched_at < TEAMS_CACHE_SECONDS:
                return [dict(t) for t in teams]
        with self.pool.connection() as conn:
            rows = conn.execute(self._q(
                "select id, area, name, buildings, staff_size, weekday_coverage, weekend_coverage, note, demo_fill "
                "from {s}.staffs order by sort_order, id")).fetchall()
        cols = ("id", "area", "name", "buildings", "staff_size", "weekday_coverage", "weekend_coverage", "note",
                "demo_fill")
        teams = [dict(zip(cols, r)) for r in rows]
        for t in teams:
            t["buildings"] = list(t["buildings"] or [])
            if t["note"] is None:
                del t["note"]
        with self._lock:
            self._teams_cache = (time.monotonic(), teams)
        return [dict(t) for t in teams]

    def _load_roster(self, team_id):
        with self.pool.connection() as conn:
            rows = conn.execute(self._q("select name from {s}.ras where team_id = %s and active order by id"),
                                (team_id,)).fetchall()
        return [r[0] for r in rows]

    def _add_ras(self, team_id, names):
        with self.pool.connection() as conn, conn.cursor() as cur:
            cur.executemany(self._q("insert into {s}.ras (team_id, name) values (%s, %s) "
                                    "on conflict (team_id, name) do nothing"),
                            [(team_id, n) for n in names])

    def _ra_ids(self, conn, team_id: str) -> dict[str, int]:
        rows = conn.execute(self._q("select name, id from {s}.ras where team_id = %s"), (team_id,)).fetchall()
        return dict(rows)

    # ---- availability ------------------------------------------------------------------------------------------
    def _load_marks(self, team_id, ym):
        dates = ym_dates(ym)
        with self.pool.connection() as conn:
            rows = conn.execute(self._q(
                "select r.name, a.night, a.mark from {s}.availability a join {s}.ras r on r.id = a.ra_id "
                "where a.team_id = %s and a.night between %s and %s"), (team_id, dates[0], dates[-1])).fetchall()
        return {(name, night): mark for name, night, mark in rows}

    def _load_target(self, team_id, ym):
        with self.pool.connection() as conn:
            row = conn.execute(self._q("select target_date from {s}.months where team_id = %s and ym = %s"),
                               (team_id, ym)).fetchone()
        return row[0] if row else None

    def _save_target(self, team_id, ym, target):
        with self.pool.connection() as conn:
            conn.execute(self._q(
                "insert into {s}.months (team_id, ym, target_date) values (%s, %s, %s) "
                "on conflict (team_id, ym) do update set target_date = excluded.target_date"), (team_id, ym, target))

    def _load_submissions(self, team_id, ym):
        with self.pool.connection() as conn:
            rows = conn.execute(self._q(
                "select r.name, s.submitted_at, s.source from {s}.submissions s join {s}.ras r on r.id = s.ra_id "
                "where s.team_id = %s and s.ym = %s and r.active"), (team_id, ym)).fetchall()
        return {name: (at, src) for name, at, src in rows}

    def _save_submission(self, team_id, ym, ra, marks, source, overwrite=True):
        with self.pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            row = cur.execute(self._q("select id from {s}.ras where team_id = %s and name = %s and active"),
                              (team_id, ra)).fetchone()
            if row is None:
                raise ValueError(f"{ra} is not on the roster of {team_id}")
            ra_id = row[0]
            cur.execute(self._q("insert into {s}.months (team_id, ym) values (%s, %s) on conflict do nothing"),
                        (team_id, ym))
            if overwrite:
                mark_sql = ("insert into {s}.availability (team_id, ra_id, night, mark) values (%s, %s, %s, %s) "
                            "on conflict (ra_id, night) do update set mark = excluded.mark, updated_at = now()")
                sub_sql = ("insert into {s}.submissions (team_id, ym, ra_id, source) values (%s, %s, %s, %s) "
                           "on conflict (ra_id, ym) do update set submitted_at = now(), source = excluded.source")
            else:
                mark_sql = ("insert into {s}.availability (team_id, ra_id, night, mark) values (%s, %s, %s, %s) "
                            "on conflict do nothing")
                sub_sql = ("insert into {s}.submissions (team_id, ym, ra_id, source) values (%s, %s, %s, %s) "
                           "on conflict do nothing")
            cur.executemany(self._q(mark_sql), [(team_id, ra_id, d, v) for d, v in sorted(marks.items())])
            cur.execute(self._q(sub_sql), (team_id, ym, ra_id, source))

    def _save_edit(self, team_id, ym, assignments, balances, result):
        with self.pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            ids = self._ra_ids(conn, team_id)
            unknown = sorted({r for rs in assignments.values() for r in rs} - set(ids))
            if unknown:
                raise ValueError(f"not on the roster of {team_id}: {', '.join(unknown)}")
            n = cur.execute(self._q("update {s}.schedules set result = %s where team_id = %s and ym = %s"),
                            (Jsonb(encode_result(result)), team_id, ym)).rowcount
            if n != 1:
                raise ValueError(f"{ym} is not published for {team_id}")
            cur.execute(self._q("delete from {s}.assignments where team_id = %s and ym = %s"), (team_id, ym))
            cur.executemany(self._q("insert into {s}.assignments (team_id, ym, night, ra_id) values (%s, %s, %s, %s)"),
                            [(team_id, ym, d, ids[r]) for d, rs in sorted(assignments.items()) for r in rs])
            self._replace_balances(cur, ids, team_id, ym, balances)

    def _delete_published(self, team_id, ym):
        with self.pool.connection() as conn:          # its assignments and balances go with it (on delete cascade)
            conn.execute(self._q("delete from {s}.schedules where team_id = %s and ym = %s"), (team_id, ym))

    def _save_balances(self, team_id, ym, balances):
        with self.pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            self._replace_balances(cur, self._ra_ids(conn, team_id), team_id, ym, balances)

    def _replace_balances(self, cur, ids, team_id, ym, balances):
        cur.execute(self._q("delete from {s}.balances where team_id = %s and ym = %s"), (team_id, ym))
        cur.executemany(self._q(
            "insert into {s}.balances (team_id, ym, ra_id, category, balance) values (%s, %s, %s, %s, %s)"),
            [(team_id, ym, ids[r], c, round(b, 4)) for (r, c), b in sorted(balances.items())])

    # ---- fairness starting point -------------------------------------------------------------------------------
    def _load_start(self, team_id, ym):
        with self.pool.connection() as conn:
            rows = conn.execute(self._q(
                "select r.name, c.weekday, c.weekend, c.sem_weekday, c.sem_weekend "
                "from {s}.starting_counts c join {s}.ras r on r.id = c.ra_id "
                "where c.team_id = %s and c.ym = %s and r.active order by r.id"), (team_id, ym)).fetchall()
        out = {}
        for name, wd, we, swd, swe in rows:
            out[name] = {"weekday": wd, "weekend": we}
            out[name].update({k: v for k, v in (("sem_weekday", swd), ("sem_weekend", swe)) if v})
        return out

    def _save_start(self, team_id, ym, counts):
        with self.pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute(self._q("delete from {s}.starting_counts where team_id = %s and ym = %s"), (team_id, ym))
            if counts is None:
                return
            ids = self._ra_ids(conn, team_id)
            unknown = sorted(set(counts) - set(ids))
            if unknown:
                raise ValueError(f"not on the roster of {team_id}: {', '.join(unknown)}")
            cur.execute(self._q("insert into {s}.months (team_id, ym) values (%s, %s) on conflict do nothing"),
                        (team_id, ym))
            cur.executemany(self._q(
                "insert into {s}.starting_counts (team_id, ym, ra_id, weekday, weekend, sem_weekday, sem_weekend) "
                "values (%s, %s, %s, %s, %s, %s, %s)"),
                [(team_id, ym, ids[r], c["weekday"], c["weekend"], c.get("sem_weekday", 0), c.get("sem_weekend", 0))
                 for r, c in counts.items()])

    # ---- published months --------------------------------------------------------------------------------------
    def _assignments_and_balances(self, conn, team_id, ym, roster_ids):
        names = {i: n for n, i in self._ra_ids(conn, team_id).items()}
        assignments = {d: [] for d in ym_dates(ym)}
        rows = conn.execute(self._q(
            "select night, ra_id from {s}.assignments where team_id = %s and ym = %s "
            "order by night, array_position(%s::bigint[], ra_id)"), (team_id, ym, roster_ids)).fetchall()
        for night, ra_id in rows:
            assignments.setdefault(night, []).append(names[ra_id])
        rows = conn.execute(self._q("select ra_id, category, balance from {s}.balances where team_id = %s and ym = %s"),
                            (team_id, ym)).fetchall()
        balances = {(names[ra_id], cat): float(bal) for ra_id, cat, bal in rows}
        return names, assignments, balances

    def _load_prior(self, team_id, ym):
        with self.pool.connection() as conn:
            row = conn.execute(self._q("select roster from {s}.schedules where team_id = %s and ym = %s"),
                               (team_id, ym)).fetchone()
            if row is None:
                return None
            _, assignments, balances = self._assignments_and_balances(conn, team_id, ym, row[0])
        return assignments, balances

    def _load_published(self, team_id, ym):
        with self.pool.connection() as conn:
            row = conn.execute(self._q(
                "select roster, coverage, availability, result, carried_from, published_at "
                "from {s}.schedules where team_id = %s and ym = %s"), (team_id, ym)).fetchone()
            if row is None:
                return None
            roster_ids, coverage, availability, result, carried_from, published_at = row
            names, assignments, balances = self._assignments_and_balances(conn, team_id, ym, roster_ids)
        return {
            "ras": [names[i] for i in roster_ids],
            "coverage": {date.fromisoformat(d): n for d, n in coverage.items()},
            "availability": {(names[int(i)], date.fromisoformat(d)): v
                             for i, marks in availability.items() for d, v in marks.items()},
            "assignments": assignments,
            "result": decode_result(result),
            "balances": balances,
            "carried_from": carried_from,
            "published_at": published_at,
        }

    def _save_published(self, team_id, ym, record):
        with self.pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            ids = self._ra_ids(conn, team_id)
            unknown = sorted(set(record["ras"]) - set(ids))
            if unknown:
                raise ValueError(f"not on the roster of {team_id}: {', '.join(unknown)}")
            availability: dict[str, dict[str, str]] = {}
            for (r, d), v in record["availability"].items():
                if r in record["ras"]:
                    availability.setdefault(str(ids[r]), {})[d.isoformat()] = v
            # Replacing an earlier version: its assignments and balances are deleted with it (on delete cascade).
            cur.execute(self._q("delete from {s}.schedules where team_id = %s and ym = %s"), (team_id, ym))
            cur.execute(self._q("insert into {s}.months (team_id, ym) values (%s, %s) on conflict do nothing"),
                        (team_id, ym))
            cur.execute(self._q(
                "insert into {s}.schedules (team_id, ym, roster, coverage, availability, result, carried_from) "
                "values (%s, %s, %s, %s, %s, %s, %s)"),
                (team_id, ym, [ids[r] for r in record["ras"]],
                 Jsonb({d.isoformat(): n for d, n in record["coverage"].items()}),
                 Jsonb(availability), Jsonb(encode_result(record["result"])), record["carried_from"]))
            cur.executemany(self._q("insert into {s}.assignments (team_id, ym, night, ra_id) values (%s, %s, %s, %s)"),
                            [(team_id, ym, d, ids[r]) for d, rs in sorted(record["assignments"].items()) for r in rs])
            cur.executemany(self._q(
                "insert into {s}.balances (team_id, ym, ra_id, category, balance) values (%s, %s, %s, %s, %s)"),
                [(team_id, ym, ids[r], c, round(b, 4)) for (r, c), b in sorted(record["balances"].items())])

    # ---- accounts and invites ----------------------------------------------------------------------------------
    _INVITE_COLS = ("id", "kind", "token_hash", "team_id", "team_ids", "user_id", "created_by", "created_at",
                    "expires_at", "revoked_at", "used_at", "ra_name")

    def _account(self, where: str, value) -> dict | None:
        with self.pool.connection() as conn:
            row = conn.execute(self._q(f"select user_id::text, email, role, display_name from {{s}}.accounts "
                                       f"where {where} = %s"), (value,)).fetchone()
        return dict(zip(("user_id", "email", "role", "display_name"), row)) if row else None

    def get_account(self, user_id):
        return self._account("user_id", user_id)

    def account_by_email(self, email):
        return self._account("email", email)

    def grd_teams(self, user_id):
        with self.pool.connection() as conn:
            rows = conn.execute(self._q(
                "select g.team_id from {s}.grd_staffs g join {s}.staffs t on t.id = g.team_id "
                "where g.user_id = %s order by t.sort_order"), (user_id,)).fetchall()
        return [r[0] for r in rows]

    def ra_claim(self, user_id):
        with self.pool.connection() as conn:
            row = conn.execute(self._q("select team_id, name from {s}.ras where user_id = %s and active"),
                               (user_id,)).fetchone()
        return (row[0], row[1]) if row else None

    def roster_detail(self, team_id):
        with self.pool.connection() as conn:
            rows = conn.execute(self._q(
                "select r.name, r.active, r.user_id::text, a.email from {s}.ras r "
                "left join {s}.accounts a on a.user_id = r.user_id where r.team_id = %s order by r.id"),
                (team_id,)).fetchall()
        return [dict(zip(("name", "active", "user_id", "email"), r)) for r in rows]

    def add_ra(self, team_id, name):
        with self.pool.connection() as conn:
            conn.execute(self._q("insert into {s}.ras (team_id, name) values (%s, %s) "
                                 "on conflict (team_id, name) do update set active = true"), (team_id, name))

    def deactivate_ra(self, team_id, name):
        with self.pool.connection() as conn:
            conn.execute(self._q("update {s}.ras set active = false, color = null where team_id = %s and name = %s"),
                         (team_id, name))

    def replace_ra(self, team_id, old, new):
        with self.pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            row = cur.execute(self._q("select id from {s}.ras where team_id = %s and name = %s and active"),
                              (team_id, old)).fetchone()
            if row is None:
                raise ValueError(f"{old} is not on the roster of {team_id}")
            old_id = row[0]
            if cur.execute(self._q("select 1 from {s}.ras where team_id = %s and name = %s"), (team_id, new)).fetchone():
                raise ValueError(f"{new} was already on the roster of {team_id}")
            new_id = cur.execute(self._q("insert into {s}.ras (team_id, name, replaces) values (%s, %s, %s) "
                                         "returning id"), (team_id, new, old_id)).fetchone()[0]
            cur.execute(self._q("update {s}.ras set active = false, color = null where id = %s"), (old_id,))
            cur.execute(self._q(
                "insert into {s}.starting_counts (team_id, ym, ra_id, weekday, weekend, sem_weekday, sem_weekend) "
                "select team_id, ym, %s, weekday, weekend, sem_weekday, sem_weekend from {s}.starting_counts "
                "where ra_id = %s"), (new_id, old_id))

    def _load_successions(self, team_id):
        with self.pool.connection() as conn:
            rows = conn.execute(self._q("select r.name, p.name from {s}.ras r join {s}.ras p on p.id = r.replaces "
                                        "where r.team_id = %s"), (team_id,)).fetchall()
        return dict(rows)

    def ra_color_choices(self, team_id):
        with self.pool.connection() as conn:
            rows = conn.execute(self._q("select name, color from {s}.ras where team_id = %s and active "
                                        "and color is not null"), (team_id,)).fetchall()
        return dict(rows)

    def set_ra_color(self, team_id, name, color):
        try:
            with self.pool.connection() as conn:
                row = conn.execute(self._q("update {s}.ras set color = %s where team_id = %s and name = %s "
                                           "and active returning id"), (color, team_id, name)).fetchone()
        except psycopg.errors.UniqueViolation:          # another RA on the staff has this colour
            return False
        return row is not None

    def create_ra_account(self, user_id, email, team_id, name):
        try:
            with self.pool.connection() as conn, conn.transaction():
                conn.execute(self._q("insert into {s}.accounts (user_id, email, role) values (%s, %s, 'ra')"),
                             (user_id, email))
                claimed = conn.execute(self._q(
                    "update {s}.ras set user_id = %s where team_id = %s and name = %s and active "
                    "and user_id is null returning id"), (user_id, team_id, name)).fetchone()
                if claimed is None:
                    raise _Rollback()
        except (_Rollback, psycopg.errors.UniqueViolation):
            return False
        return True

    def create_grd_account(self, user_id, email, team_ids, invite_id=None, role="grd", display_name=None):
        try:
            with self.pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
                if invite_id is not None and not self._use_invite(cur, invite_id):
                    raise _Rollback()
                cur.execute(self._q("insert into {s}.accounts (user_id, email, role, display_name) "
                                    "values (%s, %s, %s, %s)"), (user_id, email, role, display_name))
                cur.executemany(self._q("insert into {s}.grd_staffs (user_id, team_id) values (%s, %s)"),
                                [(user_id, t) for t in team_ids])
        except (_Rollback, psycopg.errors.UniqueViolation):
            return False
        return True

    def delete_account(self, user_id):
        with self.pool.connection() as conn, conn.transaction():
            conn.execute(self._q("update {s}.ras set color = null where user_id = %s"), (user_id,))  # goes with it
            conn.execute(self._q("delete from {s}.accounts where user_id = %s"), (user_id,))

    def add_invite(self, kind, token_hash, expires_at, team_id=None, team_ids=None, user_id=None, created_by=None,
                   replace=False, ra_name=None):
        with self.pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            if replace:
                self._revoke(cur, kind, team_id, user_id)
            cur.execute(self._q(
                "insert into {s}.invites (kind, token_hash, team_id, team_ids, user_id, created_by, expires_at, "
                "ra_name) values (%s, %s, %s, %s, %s, %s, %s, %s)"),
                (kind, token_hash, team_id, team_ids, user_id, created_by, expires_at, ra_name))

    def _invite_row(self, row) -> dict | None:
        if row is None:
            return None
        inv = dict(zip(self._INVITE_COLS, row))
        for k in ("user_id", "created_by"):
            inv[k] = str(inv[k]) if inv[k] is not None else None
        return inv

    def find_invite(self, token_hash):
        with self.pool.connection() as conn:
            row = conn.execute(self._q(f"select {', '.join(self._INVITE_COLS)} from {{s}}.invites "
                                       "where token_hash = %s"), (token_hash,)).fetchone()
        return self._invite_row(row)

    def _revoke(self, cur, kind, team_id, user_id) -> int:
        cur.execute(self._q(
            "update {s}.invites set revoked_at = now() where kind = %s and revoked_at is null "
            "and (%s::text is null or team_id = %s) and (%s::uuid is null or user_id = %s)"),
            (kind, team_id, team_id, user_id, user_id))
        return cur.rowcount

    def revoke_invites(self, kind, team_id=None, user_id=None):
        with self.pool.connection() as conn, conn.cursor() as cur:
            return self._revoke(cur, kind, team_id, user_id)

    def _use_invite(self, cur, invite_id) -> bool:
        cur.execute(self._q(
            "update {s}.invites set used_at = now() where id = %s and used_at is null and revoked_at is null "
            "and expires_at > now() returning id"), (invite_id,))
        return cur.fetchone() is not None

    def use_invite(self, invite_id):
        with self.pool.connection() as conn, conn.cursor() as cur:
            return self._use_invite(cur, invite_id)

    def release_invite(self, invite_id):
        with self.pool.connection() as conn, conn.cursor() as cur:
            # Locks the row, like _revoke does, so a release and a revoke of the same link run one after the other.
            cur.execute(self._q("update {s}.invites set used_at = null where id = %s and used_at is not null "
                                "and revoked_at is null"), (invite_id,))
            return cur.rowcount == 1

    def active_staff_invite(self, team_id):
        with self.pool.connection() as conn:
            row = conn.execute(self._q(
                f"select {', '.join(self._INVITE_COLS)} from {{s}}.invites where kind = 'staff' and team_id = %s "
                "and revoked_at is null and expires_at > now() order by created_at desc limit 1"),
                (team_id,)).fetchone()
        return self._invite_row(row)

    def grd_accounts(self):
        with self.pool.connection() as conn:
            rows = conn.execute(self._q(
                "select a.user_id::text, a.email, a.role, a.display_name, a.created_at, "
                "coalesce(array_agg(g.team_id order by t.sort_order) filter (where g.team_id is not null), "
                "'{{}}'::text[]) "
                "from {s}.accounts a left join {s}.grd_staffs g on g.user_id = a.user_id "
                "left join {s}.staffs t on t.id = g.team_id where a.role in ('grd', 'admin') "
                "group by a.user_id order by a.created_at")).fetchall()
        return [dict(zip(("user_id", "email", "role", "display_name", "created_at", "team_ids"), r)) for r in rows]

    def ra_accounts(self):
        with self.pool.connection() as conn:
            rows = conn.execute(self._q(
                "select a.user_id::text, a.email, a.created_at, r.team_id, r.name, coalesce(r.active, false) "
                "from {s}.accounts a left join {s}.ras r on r.user_id = a.user_id "
                "where a.role = 'ra' order by a.created_at")).fetchall()
        return [dict(zip(("user_id", "email", "created_at", "team_id", "name", "active"), r)) for r in rows]

    def grd_invites(self):
        with self.pool.connection() as conn:
            rows = conn.execute(self._q(f"select {', '.join(self._INVITE_COLS)} from {{s}}.invites "
                                        "where kind = 'grd' order by created_at desc")).fetchall()
        return [self._invite_row(r) for r in rows]

    def revoke_invite(self, invite_id, kind):
        with self.pool.connection() as conn, conn.cursor() as cur:
            cur.execute(self._q("update {s}.invites set revoked_at = now() where id = %s and kind = %s "
                                "and revoked_at is null and used_at is null"), (invite_id, kind))
            return cur.rowcount == 1

    def delete_invite(self, invite_id, kind):
        with self.pool.connection() as conn, conn.cursor() as cur:
            cur.execute(self._q("delete from {s}.invites where id = %s and kind = %s"), (invite_id, kind))
            return cur.rowcount == 1

    def set_grd_teams(self, user_id, team_ids):
        with self.pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute(self._q("delete from {s}.grd_staffs where user_id = %s"), (user_id,))
            cur.executemany(self._q("insert into {s}.grd_staffs (user_id, team_id) values (%s, %s)"),
                            [(user_id, t) for t in team_ids])


class _Rollback(Exception):
    """Raised inside a transaction to undo it."""
