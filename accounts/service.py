"""Accounts, invite links and who may see what (product_definition.md, "Accounts and invite links").

- An RA joins once through the staff's invite link: picks an unclaimed roster name, enters an email and password.
  The account is created already confirmed, so no email is sent. Each name can be claimed once.
- The admin account is made once from the command line (db/admin.py admin EMAIL), which prints nothing secret: it
  writes a one-time set-password link to data/private/.
- A GRD joins through a single-use GRD invite link that the admin makes in the app (or with db/admin.py). Unless the
  link names the staffs, the GRD picks their area and then the staff they're in charge of when they create the
  account.
- A GRD can make a one-time password reset link for an RA (24 hours).
- Links are long random tokens. Only a SHA-256 hash is stored, so a link is shown once, when it is made.

Every check of who may do what is here, on the server. Hiding a button in the page is never the only protection.
"""
from __future__ import annotations

import hashlib
import ipaddress
import logging
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from stores.base import DEMO_TEAM, RA_PALETTE

from .auth import AuthError, PasswordNotSaved

STAFF_INVITE_DAYS = 14
GRD_INVITE_DAYS = 14
RESET_HOURS = 24
MIN_PASSWORD = 8
# Wrong passwords count for LOCKOUT_SECONDS. A sign-in waits while any one of these limits is reached:
MAX_FAILS_PER_VISITOR_EMAIL = 5     # one visitor, one email: someone else can't lock the real user out this way
MAX_FAILS_PER_EMAIL = 20            # one email, all visitors together: limits guessing from many (or faked) addresses
MAX_FAILS_PER_VISITOR = 50          # one visitor, all emails: limits trying many accounts (high: campus Wi-Fi shares)
LOCKOUT_SECONDS = 10 * 60
MAX_TRACKED = 10_000                # most keys kept in memory, so a flood of made-up emails can't grow it forever
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class SignInPaused(AuthError):
    """A sign-in refused without checking the password, because a limit on wrong passwords is reached."""


@dataclass(frozen=True)
class Identity:
    user_id: str
    email: str
    role: str                                         # admin, grd or ra
    team_ids: tuple[str, ...] = field(default=())     # staffs a GRD runs (all staffs for an admin)
    ra_team: str | None = None                         # an RA's staff and roster name
    ra_name: str | None = None
    name: str | None = None                            # a GRD's or the admin's own name (an RA's is ra_name)

    @property
    def is_grd(self) -> bool:
        return self.role in ("grd", "admin")


def _ra_name(name: str) -> str:
    """A roster name as saved: trimmed, single spaces, 1 to 60 characters."""
    name = re.sub(r"\s+", " ", (name or "").strip())
    if not name or len(name) > 60:
        raise AuthError("Enter a name of 1 to 60 characters.")
    return name


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(32)


def clean_email(email: str) -> str:
    email = (email or "").strip().lower()
    if not EMAIL.match(email):
        raise AuthError("Enter a valid email address.")
    return email


def clean_name(name: str) -> str:
    name = re.sub(r"\s+", " ", (name or "").strip())
    if not name or len(name) > 80:
        raise AuthError("Enter your name (up to 80 characters).")
    return name


# Fastly, the network in front of Connect Cloud: its published address ranges (https://api.fastly.com/public-ip-list,
# 2026-12-10). If Fastly adds a range, a visitor reaching it would look like that Fastly server: refresh this list.
FASTLY_RANGES = tuple(ipaddress.ip_network(n) for n in (
    "23.235.32.0/20", "43.249.72.0/22", "90.98.0.0/17", "90.98.128.0/18", "103.244.50.0/24", "103.245.222.0/23",
    "103.245.224.0/24", "104.156.80.0/20", "140.248.64.0/18", "140.248.128.0/17", "146.75.0.0/17", "151.101.0.0/16",
    "157.52.64.0/18", "167.82.0.0/17", "167.82.128.0/20", "167.82.160.0/20", "167.82.224.0/20", "172.111.64.0/18",
    "185.31.16.0/22", "199.27.72.0/21", "199.232.0.0/16", "2a04:4e40::/32", "2a04:4e42::/31", "2a04:4e44::/32"))
_warned_no_fastly = False
log = logging.getLogger("duty.sign_in")             # app.py sends it to the server log


def visitor_address(forwarded_for: str | None, peer: str | None = None) -> str | None:
    """The visitor's public IP address, or None if there isn't one (local runs and tests).

    On Connect Cloud a request passes through Fastly, then Connect Cloud's own servers, so the visitor's address is in
    the X-Forwarded-For header. Each hop adds the address it was reached from on the right: Fastly adds the visitor's,
    Connect Cloud adds the Fastly server's, then its own private addresses (checked on the live app, 2026-12-10).
    Anything left of the visitor's entry was sent by the visitor and can be made up. So when the rightmost public
    entry is a Fastly server, the visitor is the entry just left of it, whatever it is: skipping more Fastly entries
    would let someone use their own Fastly service to put a made-up entry there. Without a Fastly hop (another host,
    or a range missing from FASTLY_RANGES, which is logged once), the rightmost public entry is the visitor. `peer`,
    the connection's own address, counts only when there is no X-Forwarded-For: uvicorn may already have replaced it
    with the header's leftmost, made-up entry."""
    global _warned_no_fastly
    raw = forwarded_for.split(",") if (forwarded_for or "").strip() else [peer or ""]
    entries = [parse_address(e) for e in raw]
    public = [i for i, a in enumerate(entries) if a is not None and a.is_global]
    if not public:
        return None
    last = entries[public[-1]]
    if any(last in r for r in FASTLY_RANGES):
        left = entries[public[-1] - 1] if public[-1] > 0 else None
        return str(left) if left is not None and left.is_global else None
    if len(public) > 1 and not _warned_no_fastly:
        _warned_no_fastly = True
        log.warning("X-Forwarded-For has public entries left of %s, which isn't in FASTLY_RANGES. If it is a Fastly "
                    "server, refresh FASTLY_RANGES in accounts/service.py.", last)
    return str(last)


def parse_address(entry: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """One X-Forwarded-For entry as an address, without a port, or None if it isn't one."""
    entry = entry.strip()
    if entry.startswith("["):                                        # [IPv6]:port
        entry = entry[1:].split("]")[0]
    elif entry.count(":") == 1:                                      # IPv4:port
        entry = entry.split(":")[0]
    try:
        address = ipaddress.ip_address(entry)
    except ValueError:
        return None
    if address.version == 6 and address.ipv4_mapped:                # ::ffff:1.2.3.4 is the IPv4 address 1.2.3.4
        address = address.ipv4_mapped
    return address


def check_password(password: str, confirm: str | None = None) -> None:
    if len(password or "") < MIN_PASSWORD:
        raise AuthError(f"Use a password of at least {MIN_PASSWORD} characters.")
    if confirm is not None and password != confirm:
        raise AuthError("The two passwords don't match.")


class AccountService:
    def __init__(self, store, auth):
        self.store = store
        self.auth = auth
        self._failures: dict[tuple, list[float]] = {}     # key -> times of recent wrong passwords, oldest key first
        self._lock = threading.Lock()
        self.clock = time.monotonic                       # tests replace it to step past the window

    # ---- sign-in -----------------------------------------------------------------------------------------------
    # Wrong passwords are counted three ways (see the limits at the top). Without a visitor address (local runs, or a
    # request with no public address), all such sign-ins count as one visitor for the per-email limit of 5, as before
    # this file had visitors, but not for the per-visitor limit, which would then cover everyone.
    _LIMITS = {"email": MAX_FAILS_PER_EMAIL, "visitor-email": MAX_FAILS_PER_VISITOR_EMAIL,
               "visitor": MAX_FAILS_PER_VISITOR}

    @staticmethod
    def _visitor_key(visitor: str | None) -> str | None:
        """Who to count as one visitor: the address, or for IPv6 its /64 block, which one household or phone gets."""
        if not visitor:
            return None
        try:
            address = ipaddress.ip_address(visitor)
        except ValueError:
            return visitor
        if address.version == 6 and address.ipv4_mapped:
            address = address.ipv4_mapped
        return str(ipaddress.ip_network(f"{address}/64", strict=False)) if address.version == 6 else str(address)

    @classmethod
    def _keys(cls, email: str, visitor: str | None) -> list[tuple]:
        who = cls._visitor_key(visitor)
        keys: list[tuple] = [("email", email), ("visitor-email", who or "unknown", email)]
        if who:
            keys.append(("visitor", who))
        return keys

    def _recent(self, key: tuple, now: float) -> list[float]:
        """The key's wrong passwords still inside the window. Drops the key once none are left. Call with the lock."""
        times = [t for t in self._failures.get(key, ()) if now - t < LOCKOUT_SECONDS]
        if times:
            self._failures[key] = times
        else:
            self._failures.pop(key, None)
        return times

    def _locked_out(self, email: str, visitor: str | None) -> bool:
        now = self.clock()
        with self._lock:
            return any(len(self._recent(k, now)) >= self._LIMITS[k[0]] for k in self._keys(email, visitor))

    def _record_failure(self, email: str, visitor: str | None) -> None:
        now = self.clock()
        with self._lock:
            for k in self._keys(email, visitor):
                times = self._recent(k, now)
                self._failures.pop(k, None)                          # re-insert, so the oldest keys stay first
                self._failures[k] = [*times, now]
            if len(self._failures) > MAX_TRACKED:
                self._trim(now)

    def _trim(self, now: float) -> None:
        """Bring the count of keys down to 90% of MAX_TRACKED, so this runs only now and then. Drops expired keys,
        then the rest in this order, so flooding the app with made-up emails can't wipe out a real email's count:
        per-visitor keys before per-email ones, the least used share of their limit first, then the least recently
        used. Keys at their limit go last. Call with the lock."""
        for k in list(self._failures):
            self._recent(k, now)
        target = MAX_TRACKED * 9 // 10

        def keep_longer(k: tuple) -> tuple:
            used = len(self._failures[k]) / self._LIMITS[k[0]]
            return used >= 1, k[0] == "email", used

        for k in sorted(self._failures, key=keep_longer):           # stable: equal keys stay oldest first
            if len(self._failures) <= target:
                return
            del self._failures[k]

    def identity(self, user_id: str) -> Identity | None:
        """Who this account is now, or None if it may not sign in (no account, or its roster name was removed)."""
        acct = self.store.get_account(user_id)
        if acct is None:
            return None
        name = acct.get("display_name")
        if acct["role"] == "admin":
            return Identity(user_id, acct["email"], "admin", tuple(t["id"] for t in self.store.teams()), name=name)
        if acct["role"] == "grd":
            return Identity(user_id, acct["email"], "grd", tuple(self.store.grd_teams(user_id)), name=name)
        claim = self.store.ra_claim(user_id)
        if claim is None:
            return None
        return Identity(user_id, acct["email"], "ra", ra_team=claim[0], ra_name=claim[1])

    def sign_in(self, email: str, password: str, visitor: str | None = None) -> Identity:
        """Check the password with Supabase Auth. `visitor` is the visitor's public address (visitor_address), used
        for the limits on wrong passwords and passed on to Supabase for its own per-address limit."""
        email = clean_email(email)
        if self._locked_out(email, visitor):
            raise SignInPaused("Too many wrong passwords. Wait 10 minutes and try again.")
        user_id = self.auth.sign_in(email, password or "", visitor)
        ident = self.identity(user_id) if user_id else None
        if ident is None:
            self._record_failure(email, visitor)
            raise AuthError("That email and password don't match an account.")
        with self._lock:                 # only this visitor's count: a success doesn't reset other visitors' guesses
            self._failures.pop(self._keys(email, visitor)[1], None)
        return ident

    # ---- links -------------------------------------------------------------------------------------------------
    def read_link(self, token: str) -> dict | None:
        """The link's details if it can still be used, otherwise None."""
        if not token or len(token) > 200:
            return None
        inv = self.store.find_invite(hash_token(token))
        now = datetime.now(timezone.utc)
        if inv is None or inv["revoked_at"] is not None or inv["expires_at"] <= now:
            return None
        if inv["kind"] in ("grd", "reset", "claim") and inv["used_at"] is not None:
            return None
        if inv["kind"] in ("staff", "claim"):
            inv["team"] = self.store.team(inv["team_id"])
            inv["open_names"] = [r["name"] for r in self.store.roster_detail(inv["team_id"])
                                 if r["active"] and r["user_id"] is None
                                 and (inv["kind"] == "staff" or r["name"] == inv.get("ra_name"))]
            inv["open_colors"] = self.open_colors(inv["team_id"])
        return inv

    def open_colors(self, team_id: str) -> dict[str, str]:
        """{hex: name} of the calendar colours nobody on the staff has picked, in palette order."""
        taken = set(self.store.ra_color_choices(team_id).values())
        return {c: n for c, n in RA_PALETTE.items() if c not in taken}

    def join_staff(self, token: str, name: str, email: str, password: str, confirm: str,
                   color: str | None = None) -> Identity:
        """An RA claims a roster name through the staff's invite link (or a one-time link for their name, made when
        they took over another RA's spot), and picks their calendar colour."""
        inv = self.read_link(token)
        if inv is None or inv["kind"] not in ("staff", "claim"):
            raise AuthError("This invite link has expired or was turned off. Ask your GRD for a new one.")
        if name not in inv["open_names"]:
            raise AuthError("That name has already been claimed. If it's yours, tell your GRD.")
        if color is not None and color not in RA_PALETTE:
            raise AuthError("Pick one of the colors shown.")
        if color is not None and color not in inv["open_colors"]:
            raise AuthError("Someone on your staff just picked that color. Choose another.")
        email = clean_email(email)
        check_password(password, confirm)
        if self.store.account_by_email(email):
            raise AuthError("That email already has an account. Sign in instead.")
        user_id = self.auth.create_user(email, password)
        try:
            ok = self.store.create_ra_account(user_id, email, inv["team_id"], name)
        except Exception:
            self.auth.delete_user(user_id)
            raise
        if not ok:                                   # someone claimed the name a moment ago
            self.auth.delete_user(user_id)
            raise AuthError("That name was just claimed by someone else. If it's yours, tell your GRD.")
        if inv["kind"] == "claim":
            self.store.use_invite(inv["id"])         # a one-time link
        if color is not None:
            # The database refuses a colour another RA saved a moment ago; then this RA keeps a free colour picked
            # for them, which they can't tell apart from a choice anyway.
            self.store.set_ra_color(inv["team_id"], name, color)
        return self.identity(user_id)

    def areas(self, real_only: bool = False) -> list[str]:
        """Area names that have at least one staff, in campus order. real_only leaves out the made-up demo area."""
        seen = []
        for t in self.store.teams():
            if real_only and t["id"] == DEMO_TEAM:
                continue
            if t["area"] not in seen:
                seen.append(t["area"])
        return seen

    def area_staffs(self, area: str) -> dict[str, str]:
        """{staff id: staff name} for one area, in campus order."""
        return {t["id"]: t["name"] for t in self.store.teams() if t["area"] == area}

    def join_grd(self, token: str, email: str, password: str, confirm: str, staff: str | None = None,
                 name: str = "") -> Identity:
        """A GRD creates their account through a single-use GRD invite link, with their own name (so the admin can
        see who each GRD is). If the link doesn't name the staffs, the GRD picks the staff they're in charge of."""
        inv = self.read_link(token)
        if inv is None or inv["kind"] != "grd":
            raise AuthError("This GRD invite link has expired or was already used.")
        name = clean_name(name)
        team_ids = list(inv["team_ids"] or [])
        if not team_ids:
            if staff == DEMO_TEAM or staff not in {t["id"] for t in self.store.teams()}:
                raise AuthError("Pick your area, then the staff you're in charge of.")
            team_ids = [staff]
        email = clean_email(email)
        check_password(password, confirm)
        if self.store.account_by_email(email):
            raise AuthError("That email already has an account. Sign in instead.")
        user_id = self.auth.create_user(email, password)
        try:
            ok = self.store.create_grd_account(user_id, email, team_ids, invite_id=inv["id"], display_name=name)
        except Exception:
            self.auth.delete_user(user_id)
            raise
        if not ok:
            self.auth.delete_user(user_id)
            raise AuthError("This GRD invite link was already used.")
        return self.identity(user_id)

    def reset_password(self, token: str, password: str, confirm: str) -> Identity:
        inv = self.read_link(token)
        if inv is None or inv["kind"] != "reset":
            raise AuthError("This reset link has expired or was already used. Ask your GRD for a new one.")
        check_password(password, confirm)
        # Use up the link first, so two tries at once can't both get through (the second is told the link was used,
        # even if the first then fails). If the password certainly wasn't saved, give the link back so the person can
        # try again. After a timeout or server error it may have been saved, so the link stays used.
        if not self.store.use_invite(inv["id"]):
            raise AuthError("This reset link has expired or was already used. Ask your GRD for a new one.")
        try:
            self.auth.set_password(inv["user_id"], password)
        except PasswordNotSaved as e:
            try:
                reopened = self.store.release_invite(inv["id"])
                why = "this link was replaced by a newer one in the meantime. Ask your GRD for the newest link."
            except Exception:
                log.warning("Couldn't reopen a reset link after the password wasn't saved", exc_info=True)
                reopened, why = False, "this link can't be used again. Ask your GRD for a new one."
            if reopened:
                raise
            raise AuthError(f"Your password wasn't saved, and {why}") from e
        except Exception as e:
            log.warning("Setting a password failed; it may have been saved", exc_info=True)
            raise AuthError("Something went wrong while saving your new password, and it may have been saved. Try "
                            "signing in with it. If that doesn't work, ask your GRD for a new link.") from e
        ident = self.identity(inv["user_id"])
        if ident is None:
            raise AuthError("This account can no longer sign in. Ask your GRD.")
        return ident

    # ---- GRD: team setup ---------------------------------------------------------------------------------------
    def _require_team(self, who: Identity, team_id: str) -> None:
        if not who.is_grd or team_id not in who.team_ids:
            raise PermissionError("You don't run this staff.")

    def roster_detail(self, who: Identity, team_id: str) -> list[dict]:
        self._require_team(who, team_id)
        return self.store.roster_detail(team_id)

    def add_ra(self, who: Identity, team_id: str, name: str) -> str:
        self._require_team(who, team_id)
        name = _ra_name(name)
        self.store.add_ra(team_id, name)
        return name

    def replace_ra(self, who: Identity, team_id: str, old: str, new: str) -> dict:
        """A new RA takes over a leaving RA's spot: old's account is deleted and old leaves the roster (their past
        calendars keep their name), and new joins the roster with old's catch-up balances and year-to-date nights.
        Entering old's own name again only resets their sign-in. Returns {"name", "token"}: the token of a one-time
        link (14 days) the new RA joins with, choosing their own email and password."""
        self._require_team(who, team_id)
        row = self._roster_row(team_id, old)
        if not row["active"]:
            raise AuthError(f"{old} isn't on the roster anymore.")
        new = _ra_name(new)
        if new != old and any(r["name"] == new for r in self.store.roster_detail(team_id)):
            raise AuthError(f"{new} is already a name on this staff, now or earlier. Add a last initial to tell them "
                            "apart.")
        if row["user_id"]:
            self._delete_account(row["user_id"])
        if new != old:
            self.store.replace_ra(team_id, old, new)
        token = new_token()
        self.store.add_invite("claim", hash_token(token),
                              datetime.now(timezone.utc) + timedelta(days=STAFF_INVITE_DAYS),
                              team_id=team_id, ra_name=new, created_by=who.user_id)
        return {"name": new, "token": token}

    def remove_ra(self, who: Identity, team_id: str, name: str) -> None:
        """Take a name off the roster and remove its account, if any."""
        self._require_team(who, team_id)
        row = self._roster_row(team_id, name)
        if row["user_id"]:
            self._delete_account(row["user_id"])
        self.store.deactivate_ra(team_id, name)

    def remove_claim(self, who: Identity, team_id: str, name: str) -> None:
        """Remove the account that claimed a name, which frees the name again."""
        self._require_team(who, team_id)
        row = self._roster_row(team_id, name)
        if not row["user_id"]:
            raise AuthError(f"{name} hasn't been claimed.")
        self._delete_account(row["user_id"])

    def _delete_account(self, user_id: str) -> None:
        self.auth.delete_user(user_id)               # first, so a failure leaves the account working as it was
        self.store.delete_account(user_id)

    def _roster_row(self, team_id: str, name: str) -> dict:
        for row in self.store.roster_detail(team_id):
            if row["name"] == name:
                return row
        raise AuthError(f"{name} isn't on this roster.")

    def staff_invite(self, who: Identity, team_id: str) -> dict | None:
        self._require_team(who, team_id)
        return self.store.active_staff_invite(team_id)

    def create_staff_invite(self, who: Identity, team_id: str) -> str:
        """Make a new invite link for the staff, turning off the old one. Returns the token (shown once)."""
        self._require_team(who, team_id)
        token = new_token()
        self.store.add_invite("staff", hash_token(token), datetime.now(timezone.utc) + timedelta(days=STAFF_INVITE_DAYS),
                              team_id=team_id, created_by=who.user_id, replace=True)
        return token

    def turn_off_staff_invite(self, who: Identity, team_id: str) -> int:
        self._require_team(who, team_id)
        return self.store.revoke_invites("staff", team_id=team_id)

    def create_reset_link(self, who: Identity, team_id: str, name: str) -> str:
        """A one-time link that lets this RA set a new password (24 hours). Returns the token (shown once)."""
        self._require_team(who, team_id)
        row = self._roster_row(team_id, name)
        if not row["user_id"] or not row["active"]:
            raise AuthError(f"{name} has no account yet.")
        token = new_token()
        self.store.add_invite("reset", hash_token(token), datetime.now(timezone.utc) + timedelta(hours=RESET_HOURS),
                              user_id=row["user_id"], created_by=who.user_id, replace=True)
        return token

    # ---- admin ---------------------------------------------------------------------------------------------------
    def create_grd_invite(self, team_ids: list[str] | None = None, created_by: str | None = None) -> str:
        """A single-use GRD invite link (14 days). With no team_ids the GRD picks their staff when joining.
        Returns the token (shown once)."""
        team_ids = list(team_ids or [])
        known = {t["id"] for t in self.store.teams()}
        unknown = [t for t in team_ids if t not in known]
        if unknown:
            raise ValueError(f"unknown staff ids: {unknown}")
        token = new_token()
        self.store.add_invite("grd", hash_token(token), datetime.now(timezone.utc) + timedelta(days=GRD_INVITE_DAYS),
                              team_ids=team_ids, created_by=created_by)
        return token

    def create_admin(self, email: str, name: str | None = None) -> tuple[str, str]:
        """Make the admin account, or find it if it exists, and return (user_id, token for a one-time set-password
        link). The account's first password is random and never shown; the admin sets their own with the link."""
        email = clean_email(email)
        name = clean_name(name) if name else None
        acct = self.store.account_by_email(email)
        if acct is not None and acct["role"] != "admin":
            raise ValueError(f"{email} already has a {acct['role']} account")
        if acct is None:
            user_id = self.auth.find_user_id(email)          # left over from an earlier, half-finished try
            if user_id is None:
                user_id = self.auth.create_user(email, secrets.token_urlsafe(24))
            if not self.store.create_grd_account(user_id, email, [], role="admin", display_name=name):
                raise ValueError(f"couldn't create the admin account for {email}")
        else:
            user_id = acct["user_id"]
        token = new_token()
        self.store.add_invite("reset", hash_token(token), datetime.now(timezone.utc) + timedelta(hours=RESET_HOURS),
                              user_id=user_id, replace=True)
        return user_id, token

    def _require_admin(self, who: Identity) -> None:
        if who is None or who.role != "admin":
            raise PermissionError("Only the admin can do this.")

    def admin_grd_invite(self, who: Identity) -> str:
        """The admin makes a GRD invite link in the app; the GRD picks their staff when joining."""
        self._require_admin(who)
        return self.create_grd_invite(created_by=who.user_id)

    def grd_overview(self, who: Identity) -> dict:
        """For the admin screen: GRD accounts with their staffs ("Sheehan Staff (East Campus)"), and the GRD invite
        links."""
        self._require_admin(who)
        teams = {t["id"]: t for t in self.store.teams()}
        accounts = []
        for a in self.store.grd_accounts():
            staffs = [f"{teams[t]['name']} ({teams[t]['area']})" for t in a["team_ids"] if t in teams]
            accounts.append({**a, "staffs": staffs})
        now = datetime.now(timezone.utc)
        invites = []
        for i in self.store.grd_invites():
            state = ("used" if i["used_at"] else "turned off" if i["revoked_at"]
                     else "expired" if i["expires_at"] <= now else "open")
            invites.append({**i, "state": state})
        return {"accounts": accounts, "invites": invites}

    def ra_overview(self, who: Identity) -> list[dict]:
        """For the admin screen: every RA account with its roster name and staff ("Good Counsel Staff (East
        Campus)"), whichever GRD runs that staff, or none."""
        self._require_admin(who)
        teams = {t["id"]: t for t in self.store.teams()}
        out = []
        for a in self.store.ra_accounts():
            t = teams.get(a["team_id"])
            out.append({**a, "staff": f"{t['name']} ({t['area']})" if t else None, "area": t["area"] if t else None})
        return out

    def admin_remove_ra(self, who: Identity, user_id: str, off_roster: bool = False) -> None:
        """The admin deletes an RA's account, so they can't sign in and the name is free to claim again. With
        off_roster, the name is also taken off the staff's roster (its past schedules stay)."""
        self._require_admin(who)
        row = next((a for a in self.store.ra_accounts() if a["user_id"] == user_id), None)
        if row is None:
            raise AuthError("That isn't an RA account.")
        self._delete_account(user_id)
        if off_roster and row["team_id"] and row["active"]:
            self.store.deactivate_ra(row["team_id"], row["name"])

    def turn_off_grd_invite(self, who: Identity, invite_id: int) -> bool:
        self._require_admin(who)
        return self.store.revoke_invite(invite_id, "grd")

    def delete_grd_invite(self, who: Identity, invite_id: int) -> bool:
        """Delete a GRD invite link from the admin's list (an open one stops working). GRDs who joined with it keep
        their accounts."""
        self._require_admin(who)
        return self.store.delete_invite(invite_id, "grd")

    def set_grd_staff(self, who: Identity, user_id: str, staff: str) -> None:
        """The admin moves a GRD to a different staff."""
        self._require_admin(who)
        acct = self.store.get_account(user_id)
        if acct is None or acct["role"] != "grd":
            raise AuthError("That isn't a GRD account.")
        if staff not in {t["id"] for t in self.store.teams()}:
            raise AuthError("Pick a staff.")
        self.store.set_grd_teams(user_id, [staff])

    def remove_grd(self, who: Identity, user_id: str) -> None:
        """Delete a GRD's account. The admin account can't be removed here."""
        self._require_admin(who)
        acct = self.store.get_account(user_id)
        if acct is None or acct["role"] != "grd":
            raise AuthError("That isn't a GRD account.")
        self._delete_account(user_id)
