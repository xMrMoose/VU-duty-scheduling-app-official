"""In-memory store: used by the tests, and by the app when DATABASE_URL isn't set. Everything is lost on restart."""
from __future__ import annotations

import copy
import itertools
from datetime import date, datetime, timezone

from .base import CAMPUS, BaseStore


class MemoryStore(BaseStore):
    def __init__(self):
        self._teams = [{**t, "demo_fill": True} for t in CAMPUS["staff_teams"]]
        self._rosters: dict[str, list[str]] = {}
        self._marks: dict[tuple[str, str], dict[tuple[str, date], str]] = {}      # (team, ym) -> {(ra, d): mark}
        self._subs: dict[tuple[str, str], dict[str, tuple[datetime, str]]] = {}   # (team, ym) -> {ra: (at, src)}
        self._published: dict[tuple[str, str], dict] = {}
        self._targets: dict[tuple[str, str], date | None] = {}
        self._starts: dict[tuple[str, str], dict[str, dict[str, int]]] = {}    # (team, ym) -> {ra: counts}
        self._accounts_init()

    def teams(self) -> list[dict]:
        return [dict(t) for t in self._teams]

    def _add_ras(self, team_id, names):
        roster = self._rosters.setdefault(team_id, [])
        roster += [n for n in names if n not in roster]

    def _load_marks(self, team_id, ym):
        return dict(self._marks.get((team_id, ym), {}))

    def _load_target(self, team_id, ym):
        return self._targets.get((team_id, ym))

    def _save_target(self, team_id, ym, target):
        self._targets[team_id, ym] = target

    def _load_submissions(self, team_id, ym):
        return dict(self._subs.get((team_id, ym), {}))

    def _save_submission(self, team_id, ym, ra, marks, source, overwrite=True):
        subs = self._subs.setdefault((team_id, ym), {})
        if not overwrite and ra in subs:
            return
        month = self._marks.setdefault((team_id, ym), {})
        for d, v in marks.items():
            if overwrite or (ra, d) not in month:
                month[ra, d] = v
        subs[ra] = (datetime.now(timezone.utc), source)

    def _load_prior(self, team_id, ym):
        rec = self._published.get((team_id, ym))
        return (copy.deepcopy(rec["assignments"]), dict(rec["balances"])) if rec else None

    def _load_start(self, team_id, ym):
        active = set(self._load_roster(team_id))
        return {r: dict(c) for r, c in self._starts.get((team_id, ym), {}).items() if r in active}

    def _save_start(self, team_id, ym, counts):
        if counts is None:
            self._starts.pop((team_id, ym), None)
        else:
            self._starts[team_id, ym] = {r: dict(c) for r, c in counts.items()}

    def _load_published(self, team_id, ym):
        rec = self._published.get((team_id, ym))
        return copy.deepcopy(rec) if rec else None

    def _save_published(self, team_id, ym, record):
        self._published[team_id, ym] = {**copy.deepcopy(record), "published_at": datetime.now(timezone.utc)}

    def _save_edit(self, team_id, ym, assignments, balances, result):
        rec = self._published[team_id, ym]
        rec.update(assignments=copy.deepcopy(assignments), balances=dict(balances), result=copy.deepcopy(result))

    def _delete_published(self, team_id, ym):
        self._published.pop((team_id, ym), None)

    def _save_balances(self, team_id, ym, balances):
        self._published[team_id, ym]["balances"] = dict(balances)

    # ---- accounts and invites ----------------------------------------------------------------------------------
    def _accounts_init(self):
        if not hasattr(self, "_accounts"):
            self._accounts: dict[str, dict] = {}              # user_id -> {user_id, email, role}
            self._grd: dict[str, list[str]] = {}               # user_id -> team ids
            self._claims: dict[tuple[str, str], str] = {}      # (team_id, name) -> user_id
            self._inactive: set[tuple[str, str]] = set()
            self._colors: dict[tuple[str, str], str] = {}     # (team_id, name) -> picked calendar colour
            self._invites: list[dict] = []
            self._invite_ids = itertools.count(1)                 # like the table's identity column: never reused
            self._replaces: dict[tuple[str, str], str] = {}   # (team_id, new name) -> the name it took over from

    def get_account(self, user_id):
        self._accounts_init()
        a = self._accounts.get(user_id)
        return dict(a) if a else None

    def account_by_email(self, email):
        self._accounts_init()
        return next((dict(a) for a in self._accounts.values() if a["email"] == email), None)

    def grd_teams(self, user_id):
        self._accounts_init()
        return list(self._grd.get(user_id, []))

    def ra_claim(self, user_id):
        self._accounts_init()
        for (team_id, name), uid in self._claims.items():
            if uid == user_id and (team_id, name) not in self._inactive:
                return team_id, name
        return None

    def _load_roster(self, team_id):
        self._accounts_init()
        return [n for n in self._rosters.get(team_id, []) if (team_id, n) not in self._inactive]

    def roster_detail(self, team_id):
        self._accounts_init()
        out = []
        for n in self._rosters.get(team_id, []):
            uid = self._claims.get((team_id, n))
            out.append({"name": n, "active": (team_id, n) not in self._inactive, "user_id": uid,
                        "email": self._accounts[uid]["email"] if uid else None})
        return out

    def add_ra(self, team_id, name):
        self._accounts_init()
        self._add_ras(team_id, [name])
        self._inactive.discard((team_id, name))

    def deactivate_ra(self, team_id, name):
        self._accounts_init()
        if name in self._rosters.get(team_id, []):
            self._inactive.add((team_id, name))
            self._colors.pop((team_id, name), None)

    def replace_ra(self, team_id, old, new):
        self._accounts_init()
        if old not in self._load_roster(team_id):
            raise ValueError(f"{old} is not on the roster of {team_id}")
        if new in self._rosters.get(team_id, []):
            raise ValueError(f"{new} was already on the roster of {team_id}")
        self._rosters[team_id].append(new)
        self._replaces[team_id, new] = old
        self.deactivate_ra(team_id, old)
        for (t, _), counts in self._starts.items():
            if t == team_id and old in counts:
                counts[new] = dict(counts[old])

    def _load_successions(self, team_id):
        self._accounts_init()
        return {new: old for (t, new), old in self._replaces.items() if t == team_id}

    def ra_color_choices(self, team_id):
        self._accounts_init()
        return {n: c for (t, n), c in self._colors.items() if t == team_id and (t, n) not in self._inactive}

    def set_ra_color(self, team_id, name, color):
        self._accounts_init()
        if color is None:
            self._colors.pop((team_id, name), None)
            return True
        if (name not in self._rosters.get(team_id, []) or (team_id, name) in self._inactive
                or any(c == color and n != name for n, c in self.ra_color_choices(team_id).items())):
            return False
        self._colors[team_id, name] = color
        return True

    def create_ra_account(self, user_id, email, team_id, name):
        self._accounts_init()
        if (name not in self._rosters.get(team_id, []) or (team_id, name) in self._inactive
                or (team_id, name) in self._claims or self.account_by_email(email) or user_id in self._accounts):
            return False
        self._accounts[user_id] = {"user_id": user_id, "email": email, "role": "ra", "display_name": None}
        self._claims[team_id, name] = user_id
        return True

    def create_grd_account(self, user_id, email, team_ids, invite_id=None, role="grd", display_name=None):
        self._accounts_init()
        if self.account_by_email(email) or user_id in self._accounts:
            return False
        if invite_id is not None and not self.use_invite(invite_id):
            return False
        self._accounts[user_id] = {"user_id": user_id, "email": email, "role": role, "display_name": display_name,
                                   "created_at": datetime.now(timezone.utc)}
        self._grd[user_id] = list(team_ids)
        return True

    def delete_account(self, user_id):
        self._accounts_init()
        self._accounts.pop(user_id, None)
        self._grd.pop(user_id, None)
        for k in [k for k, v in self._claims.items() if v == user_id]:   # the colour goes with the account
            self._colors.pop(k, None)
        self._claims = {k: v for k, v in self._claims.items() if v != user_id}
        self._invites = [i for i in self._invites if i["user_id"] != user_id]

    def _invite_active(self, inv, now):
        return inv["revoked_at"] is None and inv["used_at"] is None and inv["expires_at"] > now

    def add_invite(self, kind, token_hash, expires_at, team_id=None, team_ids=None, user_id=None, created_by=None,
                   replace=False, ra_name=None):
        self._accounts_init()
        if replace:
            self.revoke_invites(kind, team_id=team_id, user_id=user_id)
        self._invites.append({"id": next(self._invite_ids), "kind": kind, "token_hash": token_hash,
                              "team_id": team_id, "team_ids": list(team_ids) if team_ids is not None else None,
                              "ra_name": ra_name,
                              "user_id": user_id, "created_by": created_by, "created_at": datetime.now(timezone.utc),
                              "expires_at": expires_at, "revoked_at": None, "used_at": None})

    def find_invite(self, token_hash):
        self._accounts_init()
        return next((dict(i) for i in self._invites if i["token_hash"] == token_hash), None)

    def revoke_invites(self, kind, team_id=None, user_id=None):
        self._accounts_init()
        now, n = datetime.now(timezone.utc), 0
        for i in self._invites:
            if (i["kind"] == kind and i["revoked_at"] is None
                    and (team_id is None or i["team_id"] == team_id) and (user_id is None or i["user_id"] == user_id)):
                i["revoked_at"] = now
                n += 1
        return n

    def use_invite(self, invite_id):
        self._accounts_init()
        now = datetime.now(timezone.utc)
        for i in self._invites:
            if i["id"] == invite_id and self._invite_active(i, now):
                i["used_at"] = now
                return True
        return False

    def release_invite(self, invite_id):
        self._accounts_init()
        for i in self._invites:
            if i["id"] == invite_id and i["used_at"] is not None and i["revoked_at"] is None:
                i["used_at"] = None
                return True
        return False

    def active_staff_invite(self, team_id):
        self._accounts_init()
        now = datetime.now(timezone.utc)
        live = [i for i in self._invites if i["kind"] == "staff" and i["team_id"] == team_id
                and i["revoked_at"] is None and i["expires_at"] > now]
        return dict(live[-1]) if live else None

    def grd_accounts(self):
        self._accounts_init()
        return [{**a, "team_ids": list(self._grd.get(a["user_id"], []))}
                for a in self._accounts.values() if a["role"] in ("grd", "admin")]

    def ra_accounts(self):
        self._accounts_init()
        out = []
        for a in self._accounts.values():
            if a["role"] != "ra":
                continue
            claim = next((k for k, v in self._claims.items() if v == a["user_id"]), None)
            out.append({"user_id": a["user_id"], "email": a["email"], "created_at": a.get("created_at"),
                        "team_id": claim[0] if claim else None, "name": claim[1] if claim else None,
                        "active": bool(claim) and claim not in self._inactive})
        return out

    def grd_invites(self):
        self._accounts_init()
        return [dict(i) for i in reversed(self._invites) if i["kind"] == "grd"]

    def revoke_invite(self, invite_id, kind):
        self._accounts_init()
        now = datetime.now(timezone.utc)
        for i in self._invites:
            if i["id"] == invite_id and i["kind"] == kind and i["revoked_at"] is None and i["used_at"] is None:
                i["revoked_at"] = now
                return True
        return False

    def delete_invite(self, invite_id, kind):
        self._accounts_init()
        n = len(self._invites)
        self._invites = [i for i in self._invites if not (i["id"] == invite_id and i["kind"] == kind)]
        return len(self._invites) < n

    def set_grd_teams(self, user_id, team_ids):
        self._accounts_init()
        if user_id in self._grd:
            self._grd[user_id] = list(team_ids)
