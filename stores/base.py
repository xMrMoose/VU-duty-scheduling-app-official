"""Shared logic for the app's data stores.

The app talks to one store object. MemoryStore (stores/memory.py) keeps everything in memory, and is used for the tests
and when no database is set up. PostgresStore (stores/postgres.py) keeps everything in Supabase Postgres. Both get
their behavior from BaseStore, so they act the same; they differ only in the _load and _save methods.

All RA names here are made up. Demo rosters and demo availability are generated for staffs with demo_fill on.
"""
from __future__ import annotations

import random
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from scheduler.catalog import extra_weekend_nights, load_campus, load_hall_calendar, month_coverage, month_dates
from scheduler.ledger import check_rules, month_ledger
from scheduler.model import AVAILABLE, CATEGORIES, PREFERRED, UNAVAILABLE, MonthInput, category, solve

CAMPUS = load_campus()
HALL_CAL = load_hall_calendar()
EXTRA_WEEKEND = extra_weekend_nights(HALL_CAL)
MONTHS = ["2026-09", "2026-10", "2026-11", "2026-12", "2027-01", "2027-02", "2027-03", "2027-04", "2027-05"]
NAME_POOL = ["Ana", "Brooke", "Chris", "Diego", "Emma", "Finn", "Gia", "Hugo", "Iris", "Jay", "Kai", "Lena",
             "Milo", "Nora", "Owen", "Pia"]
DEMO_STAFF_SIZE = 8   # demo roster size for staffs whose real size isn't provided yet
# The made-up staff (Demo Hall Staff, in the Demo Campus area) that the demo GRD and demo RA accounts use, so
# real staffs like Good Counsel can go live while the demo stays available.
DEMO_TEAM = next(t["id"] for t in CAMPUS["staff_teams"] if t.get("demo"))
LOCAL_TZ = ZoneInfo("America/New_York")
# The calendar colours an RA can pick when they join, {hex: name}. No red: red marks uncovered nights. Two RAs on one
# staff never share a picked colour; RAs who haven't picked one get the next free colour (ui_helpers.ra_colors).
RA_PALETTE = {"#3b6fb6": "Blue", "#c98a2e": "Orange", "#3f8f63": "Green", "#8b55a6": "Purple", "#2b8c8c": "Teal",
              "#c45a82": "Pink", "#a8643f": "Brown", "#64748b": "Slate", "#4aa3df": "Sky", "#b59a1c": "Gold",
              "#7fa32e": "Lime", "#5a5fc8": "Indigo", "#e07a5f": "Coral", "#7d3c6b": "Plum", "#7a7a3a": "Olive",
              "#2c4a7a": "Navy"}
MARKS = (PREFERRED, AVAILABLE, UNAVAILABLE)
SOURCES = ("ra", "grd", "demo")


def month_label(ym: str) -> str:
    return datetime.strptime(ym, "%Y-%m").strftime("%B %Y")


def prev_ym(ym: str) -> str:
    y, m = map(int, ym.split("-"))
    return f"{y - 1}-12" if m == 1 else f"{y}-{m - 1:02d}"


def next_ym(ym: str) -> str:
    y, m = map(int, ym.split("-"))
    return f"{y + 1}-01" if m == 12 else f"{y}-{m + 1:02d}"


def semester_of(ym: str) -> tuple[str, list[str]]:
    """The semester a month belongs to, and its months: Fall is August to December, Spring is January to May."""
    y, m = map(int, ym.split("-"))
    if 8 <= m <= 12:
        return f"Fall {y}", [f"{y}-{k:02d}" for k in range(8, 13)]
    if 1 <= m <= 5:
        return f"Spring {y}", [f"{y}-{k:02d}" for k in range(1, 6)]
    return f"Summer {y}", [ym]


def academic_year(ym: str) -> tuple[str, list[str]]:
    """The academic year a month belongs to, like "2026–27", and its months, August to May."""
    y, m = map(int, ym.split("-"))
    start = y if m >= 8 else y - 1
    return (f"{start}–{str(start + 1)[2:]}",
            [f"{start}-{k:02d}" for k in range(8, 13)] + [f"{start + 1}-{k:02d}" for k in range(1, 6)])


def ym_dates(ym: str) -> list[date]:
    y, m = map(int, ym.split("-"))
    return month_dates(y, m)


def fmt_time(dt: datetime) -> str:
    """A saved time as Villanova sees it, e.g. "Dec 06 03:15 PM"."""
    return dt.astimezone(LOCAL_TZ).strftime("%b %d %I:%M %p")


def demo_roster(team: dict) -> list[str]:
    size = team.get("staff_size") or DEMO_STAFF_SIZE
    if team["id"] == DEMO_TEAM:
        return NAME_POOL[:size]
    return sorted(random.Random(team["id"]).sample(NAME_POOL, size))


def demo_marks(team_id: str, ym: str, ra: str, dates: list[date], cov: dict[date, int]) -> dict[date, str]:
    """Made-up availability for one RA and month: about 25% Preferred, 15% Unavailable. Same input, same output."""
    rng = random.Random(f"{team_id}:{ym}:{ra}")
    marks = {}
    for d in dates:
        if cov[d] == 0:
            continue                          # break nights are not part of the form
        u = rng.random()
        marks[d] = PREFERRED if u < 0.25 else UNAVAILABLE if u >= 0.85 else AVAILABLE
    if team_id == DEMO_TEAM and ym == "2026-10" and ra == "Diego":
        for d in marks:                       # demo story: Diego away every October weekend
            if category(d, EXTRA_WEEKEND) == "weekend":
                marks[d] = UNAVAILABLE
    return marks


START = "start"     # carried_from value when the month started from balances the GRD entered
# A starting point holds each RA's weekday and weekend nights so far this year. For a spring month after January it
# can also hold the part of those nights already worked this semester (the rest is from the fall). Stored only when
# not zero. In the fall the whole year so far is this semester, so the part isn't needed.
SEM_KEYS = {"weekday": "sem_weekday", "weekend": "sem_weekend"}
# The nights the GRD enters are the only numbers fairness uses: for an RA new to the staff, the GRD enters about the
# staff average so they start even.


def start_semester_part(ym: str, counts: dict[str, int], c: str) -> int:
    """How many of a starting point's nights in category c (entered for month ym) fall in ym's semester."""
    return counts[c] if int(ym[5:]) >= 8 else counts.get(SEM_KEYS[c], 0)


def _clean_start(c: dict) -> dict:
    """One RA's starting point as stored: the nights, and the semester part only when not 0."""
    out = {k: c[k] for k in CATEGORIES}
    out.update({k: c[k] for k in SEM_KEYS.values() if c.get(k)})
    return out


def start_balances(counts: dict[str, dict]) -> dict[tuple[str, str], float]:
    """Catch-up balances from a starting point: each RA's nights so far minus the staff average, per category. With
    the whole staff present all along, this equals nights worked minus fair share, the same balance carry-forward
    keeps."""
    out = {}
    for c in CATEGORIES:
        avg = sum(x[c] for x in counts.values()) / len(counts)
        for r, x in counts.items():
            out[r, c] = round(x[c] - avg, 4)
    return out


def balances_from_ledger(ras: list[str], ledger: dict) -> dict[tuple[str, str], float]:
    return {(r, c): ledger[r]["balance"][c] for r in ras for c in CATEGORIES}


class BaseStore:
    """The app's data operations. Subclasses provide storage through the _load and _save methods."""

    # ---- storage, provided by subclasses -----------------------------------------------------------------------
    def teams(self) -> list[dict]:
        """Every staff, in catalog order: id, area, name, buildings, staff_size, weekday_coverage, weekend_coverage,
        note, demo_fill."""
        raise NotImplementedError

    def _load_roster(self, team_id: str) -> list[str]:
        raise NotImplementedError

    def _add_ras(self, team_id: str, names: list[str]) -> None:
        """Add RAs to a roster. Names already there are left alone."""
        raise NotImplementedError

    def _load_marks(self, team_id: str, ym: str) -> dict[tuple[str, date], str]:
        raise NotImplementedError

    def _load_target(self, team_id: str, ym: str) -> date | None:
        """The month's target submission date, or None if the GRD hasn't set one."""
        raise NotImplementedError

    def _save_target(self, team_id: str, ym: str, target: date | None) -> None:
        raise NotImplementedError

    def _load_submissions(self, team_id: str, ym: str) -> dict[str, tuple[datetime, str]]:
        """{ra: (submitted_at, source)}"""
        raise NotImplementedError

    def _save_submission(self, team_id: str, ym: str, ra: str, marks: dict[date, str], source: str,
                         overwrite: bool = True) -> None:
        """Save one RA's marks for a month and record the submission, together. With overwrite=False nothing that
        already exists is changed (used for demo data, so it can never replace a real submission)."""
        raise NotImplementedError

    def _load_prior(self, team_id: str, ym: str) -> tuple[dict[date, list[str]], dict[tuple[str, str], float]] | None:
        """A published month's final assignments and end-of-month balances, or None if it isn't published."""
        raise NotImplementedError

    def _load_start(self, team_id: str, ym: str) -> dict[str, dict[str, int]]:
        """The GRD's starting point for a month: {ra: {"weekday": n, "weekend": n}} nights worked before the month.
        Empty if none was entered. Only active RAs are included."""
        raise NotImplementedError

    def _save_start(self, team_id: str, ym: str, counts: dict[str, dict[str, int]] | None) -> None:
        """Replace the month's starting point with counts (all at once), or remove it when counts is None."""
        raise NotImplementedError

    def _load_published(self, team_id: str, ym: str) -> dict | None:
        """A published month as saved: ras, coverage, availability, assignments, result (without assignments),
        balances, carried_from, published_at. None if it isn't published."""
        raise NotImplementedError

    def _save_published(self, team_id: str, ym: str, record: dict) -> None:
        """Save a published month, replacing any earlier version, all at once or not at all."""
        raise NotImplementedError

    def _save_edit(self, team_id: str, ym: str, assignments: dict[date, list[str]],
                   balances: dict[tuple[str, str], float], result: dict) -> None:
        """Replace a published month's assignments, balances and result (with its edit log), all at once. Everything
        else, including when it was first published, stays."""
        raise NotImplementedError

    def _delete_published(self, team_id: str, ym: str) -> None:
        """Remove a published month with its assignments and balances."""
        raise NotImplementedError

    def _save_balances(self, team_id: str, ym: str, balances: dict[tuple[str, str], float]) -> None:
        """Replace a published month's end-of-month balances (when an earlier month changed)."""
        raise NotImplementedError

    # ---- accounts and invites, provided by subclasses ----------------------------------------------------------
    # Accounts link a Supabase Auth user to a role. Passwords never reach the store.
    def get_account(self, user_id: str) -> dict | None:
        """{user_id, email, role} or None."""
        raise NotImplementedError

    def account_by_email(self, email: str) -> dict | None:
        raise NotImplementedError

    def grd_teams(self, user_id: str) -> list[str]:
        raise NotImplementedError

    def ra_claim(self, user_id: str) -> tuple[str, str] | None:
        """(team_id, name) of the active roster name this account claimed, or None."""
        raise NotImplementedError

    def roster_detail(self, team_id: str) -> list[dict]:
        """Every roster name, removed ones included: {name, active, user_id, email}."""
        raise NotImplementedError

    def add_ra(self, team_id: str, name: str) -> None:
        """Add a name to the roster, or bring back one that was removed."""
        raise NotImplementedError

    def deactivate_ra(self, team_id: str, name: str) -> None:
        """Take a name off the roster. Its history stays; its account can no longer sign in; its colour is freed."""
        raise NotImplementedError

    def replace_ra(self, team_id: str, old: str, new: str) -> None:
        """new takes over old's spot: old leaves the roster (its history stays, under its own name), new joins it,
        remembers whom it replaced, and gets copies of old's starting points. new must not be a name the staff has
        ever had."""
        raise NotImplementedError

    def _load_successions(self, team_id: str) -> dict[str, str]:
        """{new name: old name} for every RA on the staff who took over another RA's spot."""
        raise NotImplementedError

    def heirs(self, team_id: str) -> dict[str, str]:
        """{replaced RA: the RA who holds that spot now}, following a chain of replacements to its end."""
        nxt = {old: new for new, old in self._load_successions(team_id).items()}
        out = {}
        for old, new in nxt.items():
            seen = {old}
            while new in nxt and new not in seen:
                seen.add(new)
                new = nxt[new]
            out[old] = new
        return out

    def _inherit(self, team_id: str, balances: dict[tuple[str, str], float]) -> dict[tuple[str, str], float]:
        """Balances with each RA who took over a spot given the balance of the latest RA before them in that spot
        who has one (when they have none of their own yet)."""
        succ = self._load_successions(team_id)
        if not succ:
            return balances
        out = dict(balances)
        for new in succ:
            for c in CATEGORIES:
                cur, seen = new, set()
                while (cur, c) not in balances and cur in succ and cur not in seen:
                    seen.add(cur)
                    cur = succ[cur]
                if (new, c) not in balances and (cur, c) in balances:
                    out[new, c] = balances[cur, c]
        return out

    def ra_color_choices(self, team_id: str) -> dict[str, str]:
        """{name: colour} for the RAs on the roster who picked a calendar colour."""
        raise NotImplementedError

    def set_ra_color(self, team_id: str, name: str, color: str | None) -> bool:
        """Save an RA's calendar colour (None clears it). False if another RA on the staff has it already."""
        raise NotImplementedError

    def create_ra_account(self, user_id: str, email: str, team_id: str, name: str) -> bool:
        """Add the account and claim the name together. False (and nothing saved) if the name is taken or removed."""
        raise NotImplementedError

    def create_grd_account(self, user_id: str, email: str, team_ids: list[str], invite_id: int | None = None,
                           role: str = "grd", display_name: str | None = None) -> bool:
        """Add a GRD account and its staffs together. With invite_id, the invite is used up in the same step; False
        (and nothing saved) if it was already used, turned off or expired."""
        raise NotImplementedError

    def delete_account(self, user_id: str) -> None:
        """Remove an account. A claimed roster name becomes unclaimed again."""
        raise NotImplementedError

    def add_invite(self, kind: str, token_hash: str, expires_at: datetime, team_id: str | None = None,
                   team_ids: list[str] | None = None, user_id: str | None = None, created_by: str | None = None,
                   replace: bool = False) -> None:
        """Save a link's token hash. With replace, earlier active links of the same kind for the same staff (or
        user) are turned off in the same step."""
        raise NotImplementedError

    def find_invite(self, token_hash: str) -> dict | None:
        raise NotImplementedError

    def revoke_invites(self, kind: str, team_id: str | None = None, user_id: str | None = None) -> int:
        """Turn off the links of a kind for a staff or user, used ones included: a link in the middle of being used
        may be given back by release_invite(), and must then stay off. Returns how many."""
        raise NotImplementedError

    def use_invite(self, invite_id: int) -> bool:
        """Mark a single-use link used. False if it was already used, turned off or expired."""
        raise NotImplementedError

    def release_invite(self, invite_id: int) -> bool:
        """Undo use_invite() when the step it guarded certainly didn't happen (Supabase refused the new password), so
        the link works again. Only the caller whose use_invite() returned True may call this, so a link is still used
        at most once. A link turned off in the meantime (for example replaced by a newer one) stays off. False if
        nothing was released."""
        raise NotImplementedError

    def active_staff_invite(self, team_id: str) -> dict | None:
        """The staff's current invite link (not turned off, not expired), or None."""
        raise NotImplementedError

    def grd_accounts(self) -> list[dict]:
        """Every GRD and admin account: {user_id, email, role, team_ids, created_at}, oldest first."""
        raise NotImplementedError

    def ra_accounts(self) -> list[dict]:
        """Every RA account: {user_id, email, created_at, team_id, name, active}, oldest first. team_id and name are
        the roster name it claimed (None if it has none); active is False when that name was taken off the roster."""
        raise NotImplementedError

    def grd_invites(self) -> list[dict]:
        """Every GRD invite link (newest first), with the same fields as find_invite()."""
        raise NotImplementedError

    def revoke_invite(self, invite_id: int, kind: str) -> bool:
        """Turn off one unused link of this kind. False if it was already used or turned off."""
        raise NotImplementedError

    def delete_invite(self, invite_id: int, kind: str) -> bool:
        """Delete one link of this kind, whatever its state; an open link stops working. False if there's none."""
        raise NotImplementedError

    def set_grd_teams(self, user_id: str, team_ids: list[str]) -> None:
        """Replace the staffs a GRD runs."""
        raise NotImplementedError

    # ---- staffs and rosters ------------------------------------------------------------------------------------
    def team(self, team_id: str) -> dict:
        for t in self.teams():
            if t["id"] == team_id:
                return t
        raise KeyError(f"no staff with id {team_id!r}")

    def roster(self, team: dict) -> list[str]:
        names = self._load_roster(team["id"])
        if not names and team.get("demo_fill"):
            self._add_ras(team["id"], demo_roster(team))
            names = self._load_roster(team["id"])
        return names

    # ---- availability ------------------------------------------------------------------------------------------
    def month_frame(self, team: dict, ym: str) -> tuple[list[date], dict[date, int]]:
        dates = ym_dates(ym)
        return dates, month_coverage(team, dates, HALL_CAL)

    def _fill_demo(self, team: dict, ym: str) -> dict[str, tuple[datetime, str]]:
        """For demo staffs, give every RA who hasn't submitted made-up availability. Returns the submissions."""
        subs = self._load_submissions(team["id"], ym)
        if not team.get("demo_fill"):
            return subs
        missing = [r for r in self.roster(team) if r not in subs]
        if missing:
            dates, cov = self.month_frame(team, ym)
            for r in missing:
                self._save_submission(team["id"], ym, r, demo_marks(team["id"], ym, r, dates, cov), "demo",
                                      overwrite=False)
            subs = self._load_submissions(team["id"], ym)
        return subs

    def marks_for(self, team: dict, ym: str) -> dict[tuple[str, date], str]:
        self._fill_demo(team, ym)
        return self._load_marks(team["id"], ym)

    def submissions(self, team: dict, ym: str) -> dict[str, str]:
        """{ra: "demo data" or the time they submitted} for everyone who has submitted."""
        subs = self._fill_demo(team, ym)
        return {r: "demo data" if src == "demo" else fmt_time(at) for r, (at, src) in subs.items()}

    def target_date(self, team: dict, ym: str) -> date | None:
        return self._load_target(team["id"], ym)

    def set_target_date(self, team: dict, ym: str, target: date | None) -> None:
        if target is not None and not isinstance(target, date):
            raise ValueError("target must be a date")
        self._save_target(team["id"], ym, target)

    def submission_status(self, team: dict, ym: str, today: date | None = None) -> dict:
        """Who has submitted for the month, against the target date. Late submissions are fine; they're only noted.
        Returns {"target", "done", "total", "not_on_roster", "rows": [{ra, submitted, when, source, late, overdue}]}.
        total counts the staff's full size, so RAs not on the roster yet count as not submitted (not_on_roster)."""
        target = self.target_date(team, ym)
        today = today or datetime.now(LOCAL_TZ).date()
        subs = self._fill_demo(team, ym)
        rows = []
        for r in self.roster(team):
            if r in subs:
                at, src = subs[r]
                rows.append({"ra": r, "submitted": True, "when": "demo data" if src == "demo" else fmt_time(at),
                             "source": src, "overdue": False,
                             "late": bool(target and src != "demo" and at.astimezone(LOCAL_TZ).date() > target)})
            else:
                rows.append({"ra": r, "submitted": False, "when": None, "source": None, "late": False,
                             "overdue": bool(target and today > target)})
        short = self.roster_shortfall(team)
        return {"target": target, "done": sum(x["submitted"] for x in rows), "total": len(rows) + short,
                "not_on_roster": short, "rows": rows}

    def missing_submissions(self, team: dict, ym: str) -> list[str]:
        done = self.submissions(team, ym)
        return [r for r in self.roster(team) if r not in done]

    def roster_shortfall(self, team: dict) -> int:
        """How many RAs the roster is short of the staff's size (data/campus.json). 0 if the size isn't known."""
        return max(0, (team.get("staff_size") or 0) - len(self.roster(team)))

    def run_blockers(self, team: dict, ym: str) -> list[str]:
        """Why the month can't be optimized yet: the roster must reach the staff's size, and every RA on it must have
        availability for the month (submitted by the RA, entered by the GRD, or demo data). [] when it can run."""
        out = []
        short = self.roster_shortfall(team)
        if short:
            out.append(f"{team['name']} has {team['staff_size']} RAs, but only {len(self.roster(team))} are on the "
                       f"roster. Add the {'missing RA' if short == 1 else f'{short} missing RAs'} in Team setup.")
        missing = self.missing_submissions(team, ym)
        if missing:
            out.append(f"Still waiting on availability from {', '.join(missing)}. You can enter it for them with "
                       "'Enter availability for an RA'.")
        return out

    def submit(self, team: dict, ym: str, ra: str, marks: dict[date, str], source: str = "ra") -> None:
        """Save an RA's marks for every open night of the month."""
        if ra not in self.roster(team):
            raise ValueError(f"{ra} is not on the {team['name']} roster")
        if source not in SOURCES:
            raise ValueError(f"unknown source {source!r}")
        dates, cov = self.month_frame(team, ym)
        open_nights = {d for d in dates if cov[d] > 0}
        if set(marks) != open_nights:
            raise ValueError(f"marks must cover exactly the {len(open_nights)} open nights of {month_label(ym)}")
        if any(v not in MARKS for v in marks.values()):
            raise ValueError("each mark must be P, A or U")
        self._save_submission(team["id"], ym, ra, marks, source, overwrite=True)

    # ---- scheduling --------------------------------------------------------------------------------------------
    # ---- fairness starting point -------------------------------------------------------------------------------
    def start_counts(self, team: dict, ym: str) -> dict[str, dict[str, int]]:
        """The starting point the GRD entered for this month, or {} if none."""
        return self._load_start(team["id"], ym)

    def set_start_counts(self, team: dict, ym: str, counts: dict[str, dict[str, int]] | None) -> None:
        """Save the weekday and weekend nights each RA worked before this month (for example, when the staff starts
        using the app in January). It replaces carry-forward for this month. None removes it."""
        if counts is not None:
            roster = set(self.roster(team))
            unknown = sorted(set(counts) - roster)
            if unknown:
                raise ValueError(f"not on the {team['name']} roster: {', '.join(unknown)}")
            if not counts:
                raise ValueError("enter nights for at least one RA")
            keys = set(CATEGORIES) | set(SEM_KEYS.values())
            for r, c in counts.items():
                given = {k: v for k, v in c.items() if v is not None}
                if (not set(CATEGORIES) <= set(given) or set(given) - keys
                        or any(type(v) is not int or not 0 <= v <= 500 for v in given.values())):
                    raise ValueError(f"{r}: nights must be whole numbers from 0 to 500")
                if any(c.get(SEM_KEYS[k], 0) > c[k] for k in CATEGORIES):
                    raise ValueError(f"{r}: nights this semester can't be more than nights this year")
            counts = {r: _clean_start(c) for r, c in counts.items()}
        self._save_start(team["id"], ym, counts)

    def counts_so_far(self, team: dict, ym: str) -> dict[str, dict[str, int]]:
        """Weekday and weekend nights each RA on the roster worked before this month: the month's starting point if
        the GRD entered one, else the previous month's total plus what it published, else 0. Prefills the GRD's form."""
        start = self._load_start(team["id"], ym)
        roster = self.roster(team)
        if start:
            return {r: dict(start.get(r, {c: 0 for c in CATEGORIES})) for r in roster}
        prev = prev_ym(ym)
        prior = self._load_prior(team["id"], prev) if prev >= MONTHS[0] else None
        if prior is None:
            return {r: {c: 0 for c in CATEGORIES} for r in roster}
        out = self.counts_so_far(team, prev)
        heirs = self.heirs(team["id"])             # a replaced RA's nights count for whoever holds their spot now
        for d, rs in prior[0].items():
            for r in rs:
                r = heirs.get(r, r)
                if r in out:
                    out[r][category(d, EXTRA_WEEKEND)] += 1
        return out

    def nights_to_date(self, team: dict, ym: str) -> dict[str, dict[str, dict[str, int]]]:
        """Nights each RA worked before ym: {"semester": {ra: {weekday, weekend}}, "year": {...}}, in ym's semester
        (Fall: August to December, Spring: January to May) and its academic year (August to May). Counted from the
        latest starting point the GRD entered this year, at or before ym, plus the published months from then on;
        without one, from the published months of the year. An RA with no nights is left out (read as 0)."""
        sem_months = set(semester_of(ym)[1])
        year = [m for m in academic_year(ym)[1] if m <= ym]
        start_m, start = None, {}
        for m in reversed(year):
            start = self._load_start(team["id"], m)
            if start:
                start_m = m
                break
        sem: dict[str, dict[str, int]] = {}
        yr: dict[str, dict[str, int]] = {}
        heirs = self.heirs(team["id"])

        def add(out, r, c, n):
            if n:
                out.setdefault(r, {k: 0 for k in CATEGORIES})[c] += n

        for r, x in start.items():
            for c in CATEGORIES:
                add(yr, r, c, x[c])
                if start_m in sem_months:
                    add(sem, r, c, start_semester_part(start_m, x, c))
        for m in year:
            if m == ym or (start_m and m < start_m):
                continue
            rec = self._load_published(team["id"], m)
            if rec is None:
                continue
            for d, rs in rec["assignments"].items():
                c = category(d, EXTRA_WEEKEND)
                for r in rs:
                    r = heirs.get(r, r)            # a replaced RA's nights count for whoever holds their spot now
                    add(yr, r, c, 1)
                    if m in sem_months:
                        add(sem, r, c, 1)
        return {"semester": sem, "year": yr}

    def _prior(self, team: dict, ym: str):
        """(last month's assignments, starting balances, where the balances came from) for running a month.
        A starting point the GRD entered wins over carry-forward ("start"); otherwise last month's published
        balances (its "YYYY-MM"); otherwise everyone starts even (None)."""
        prior = self._load_prior(team["id"], prev_ym(ym))
        assignments = prior[0] if prior else {}
        start = self._load_start(team["id"], ym)
        if start:
            return assignments, start_balances(start), START
        if prior:
            return assignments, self._inherit(team["id"], prior[1]), prev_ym(ym)
        return assignments, {}, None

    def month_input(self, team: dict, ym: str) -> tuple[MonthInput, str | None]:
        dates, cov = self.month_frame(team, ym)
        prior_assignments, prior_balance, carried = self._prior(team, ym)
        inp = MonthInput(self.roster(team), dates, self.marks_for(team, ym), cov,
                         prior_assignments=prior_assignments,
                         prior_balance=prior_balance,
                         extra_weekend=EXTRA_WEEKEND)
        return inp, carried

    def run(self, team: dict, ym: str, locked=(), blocked=()) -> dict:
        """Solve the month. locked: (ra, date) pairs kept on duty; blocked: pairs kept off. Raises LockConflict
        (a ValueError listing the reasons) when the locks break a hard rule."""
        inp, carried = self.month_input(team, ym)
        inp.locked, inp.blocked = set(locked), set(blocked)
        result = solve(inp)
        return {"key": (team["id"], ym), "inp": inp, "result": result,
                "ledger": month_ledger(inp, result["assignments"]), "carried_from": carried}

    def publish(self, draft: dict) -> list[str]:
        """Publish a draft, replacing any earlier version. Returns the later published months whose balances were
        recalculated because they carry forward from this one."""
        team_id, ym = draft["key"]
        inp, result = draft["inp"], draft["result"]
        self._save_published(team_id, ym, {
            "ras": list(inp.ras),
            "coverage": dict(inp.coverage),
            "availability": dict(inp.availability),
            "assignments": {d: list(result["assignments"].get(d, [])) for d in inp.dates},
            "result": {k: v for k, v in result.items() if k not in ("assignments", "edits")},
            "balances": balances_from_ledger(inp.ras, draft["ledger"]),
            "carried_from": draft.get("carried_from"),
        })
        return self._carry_forward(self.team(team_id), ym)

    def unpublish(self, team: dict, ym: str) -> None:
        """Delete a published month: its calendar, edit history and balances. Availability, submissions and starting
        points stay, so the month can be run and published again. Refused while the next month is published, because
        it carries forward from this one and checks back-to-back nights against it."""
        if self._load_published(team["id"], ym) is None:
            raise ValueError(f"{month_label(ym)} isn't published.")
        nxt = next_ym(ym)
        if self._load_published(team["id"], nxt) is not None:
            raise ValueError(f"{month_label(nxt)} is published and builds on {month_label(ym)}. Delete "
                             f"{month_label(nxt)}'s calendar first.")
        self._delete_published(team["id"], ym)

    # ---- edits after publishing --------------------------------------------------------------------------------
    def preview_edit(self, team: dict, ym: str, changes: dict[date, list[str]]) -> dict:
        """The published month with some nights changed, shaped like published() (so the app can show it), plus:
        problems (every rule the edited calendar breaks), new_problems (the ones the edit adds, including at the
        start of next month if it's published) and changed (the nights that differ). Raises ValueError for a change
        that can't be saved at all (a name not on the month's roster, a night not in the month, a break night)."""
        pub = self.published(team, ym)
        if pub is None:
            raise ValueError(f"{month_label(ym)} isn't published")
        inp, before = pub["inp"], pub["result"]["assignments"]
        after = {d: list(rs) for d, rs in before.items()}
        for d, rs in changes.items():
            if d not in inp.coverage:
                raise ValueError(f"{d} is not in {month_label(ym)}")
            if inp.coverage[d] == 0 and rs:
                raise ValueError(f"{d:%a %b %d} is a break night, scheduled separately")
            unknown = [r for r in rs if r not in inp.ras]
            if unknown:
                raise ValueError(f"not on the {month_label(ym)} roster: {', '.join(unknown)}")
            if len(set(rs)) != len(rs):
                raise ValueError(f"{d:%a %b %d}: an RA is listed twice")
            after[d] = list(rs)
        changed = sorted(d for d in inp.dates if sorted(after.get(d, [])) != sorted(before.get(d, [])))
        uncovered = {d: inp.coverage[d] - len(after[d]) for d in inp.dates if len(after[d]) < inp.coverage[d]}
        result = {**pub["result"], "assignments": after, "uncovered": uncovered,
                  # the solver's explanations still hold for nights the edit didn't touch
                  "diagnosis": [i for i in pub["result"].get("diagnosis", []) if i["date"] not in changed]}
        problems = check_rules(inp, after)
        new = [p for p in problems if p not in set(check_rules(inp, before))]
        nxt = self.published(team, next_ym(ym))
        if nxt is not None:
            n_inp = nxt["inp"]
            then = set(check_rules(n_inp, nxt["result"]["assignments"]))
            n_inp.prior_assignments = after
            new += [f"next month: {p}" for p in check_rules(n_inp, nxt["result"]["assignments"]) if p not in then]
        return {**pub, "result": result, "ledger": month_ledger(inp, after), "problems": problems,
                "new_problems": new, "changed": changed}

    def edit_published(self, team: dict, ym: str, changes: dict[date, list[str]], by: str, note: str = "") -> dict:
        """Save edits to a published month (for example a swap between RAs). Rules may break: the problems are
        recorded in the edit log, not refused. Balances are recalculated from the edited calendar, and so are later
        published months that carry forward from it. Returns the log entry."""
        prev = self.preview_edit(team, ym, changes)
        if not prev["changed"]:
            raise ValueError("nothing changed")
        before = self.published(team, ym)["result"]["assignments"]
        entry = {
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "by": by,
            "note": note.strip()[:300],
            "changes": [{"night": d.isoformat(), "from": before.get(d, []), "to": prev["result"]["assignments"][d]}
                        for d in prev["changed"]],
            "problems": prev["new_problems"],
        }
        result = {k: v for k, v in prev["result"].items() if k != "assignments"}
        result["edits"] = list(result.get("edits", [])) + [entry]
        self._save_edit(team["id"], ym, prev["result"]["assignments"],
                        balances_from_ledger(prev["inp"].ras, prev["ledger"]), result)
        entry["recalculated"] = self._carry_forward(team, ym)
        return entry

    def _carry_forward(self, team: dict, ym: str) -> list[str]:
        """After a published month changes, recalculate the balances of the published months after it that carry
        forward from it, in order, stopping at the first that doesn't. Their calendars don't change."""
        done = []
        n = next_ym(ym)
        while n in MONTHS:
            rec = self._load_published(team["id"], n)
            if rec is None or rec["carried_from"] != prev_ym(n):
                break
            prior = self._load_prior(team["id"], prev_ym(n))
            inp = MonthInput(rec["ras"], ym_dates(n), rec["availability"], rec["coverage"],
                             prior_balance=self._inherit(team["id"], prior[1]) if prior else {},
                             extra_weekend=EXTRA_WEEKEND)
            self._save_balances(team["id"], n, balances_from_ledger(inp.ras, month_ledger(inp, rec["assignments"])))
            done.append(n)
            n = next_ym(n)
        return done

    def published(self, team: dict, ym: str) -> dict | None:
        """A published month, shaped like a draft from run(), plus balances and published_at."""
        rec = self._load_published(team["id"], ym)
        if rec is None:
            return None
        prior = self._load_prior(team["id"], prev_ym(ym))
        inp = MonthInput(rec["ras"], ym_dates(ym), rec["availability"], rec["coverage"],
                         prior_assignments=prior[0] if prior else {},
                         extra_weekend=EXTRA_WEEKEND)
        # The balances it started from, worked back from the balances saved at publishing (saved = start + nights -
        # share). So the published view stays as published, even if an earlier month or starting point changes later.
        share = {c: inp.share(c) for c in CATEGORIES}
        for r in inp.ras:
            for c in CATEGORIES:
                n = sum(1 for d, rs in rec["assignments"].items() if r in rs and inp.cat(d) == c)
                start = rec["balances"].get((r, c), 0.0) - n + share[c]
                if abs(start) >= 0.00005:
                    inp.prior_balance[r, c] = round(start, 4)
        result = {**rec["result"], "assignments": rec["assignments"]}
        return {"key": (team["id"], ym), "inp": inp, "result": result,
                "ledger": month_ledger(inp, rec["assignments"]), "balances": rec["balances"],
                "carried_from": rec["carried_from"], "published_at": fmt_time(rec["published_at"])}
