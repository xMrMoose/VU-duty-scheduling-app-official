"""Tests for accounts, invite links and permissions. Each runs against the in-memory store, and against Supabase
Postgres (a throwaway schema) when DATABASE_URL is set. Passwords are checked by FakeAuth, an in-memory stand-in for
Supabase Auth, so these tests never create real accounts.

Run from the app folder:  python -m pytest -q
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from accounts import AccountService, AuthError, FakeAuth, PasswordNotSaved, SupabaseAuth  # noqa: E402
from accounts.service import (  # noqa: E402
    LOCKOUT_SECONDS, MAX_FAILS_PER_VISITOR, SignInPaused, hash_token, visitor_address)
from ui_helpers import ra_colors  # noqa: E402
from tests.test_store import store  # noqa: E402,F401  (the same store fixture: memory, then Postgres)

DEMO, SHEEHAN = "demo-hall", "east-sheehan"
PW = "correct-horse-1"


@pytest.fixture
def svc(store):  # noqa: F811
    s = AccountService(store, FakeAuth())
    store.roster(store.team(DEMO))                                   # demo roster: Ana ... Finn
    return s


def make_grd(svc, teams=(DEMO,), email="grd@example.com"):
    uid = svc.auth.create_user(email, PW)
    assert svc.store.create_grd_account(uid, email, list(teams))
    return svc.identity(uid)


def test_ra_joins_with_the_staff_link_and_signs_in(svc):
    grd = make_grd(svc)
    token = svc.create_staff_invite(grd, DEMO)
    link = svc.read_link(token)
    assert link["kind"] == "staff" and "Ana" in link["open_names"]
    ana = svc.join_staff(token, "Ana", " Ana@Example.com ", PW, PW)
    assert (ana.role, ana.ra_team, ana.ra_name, ana.email) == ("ra", DEMO, "Ana", "ana@example.com")
    assert "Ana" not in svc.read_link(token)["open_names"]
    assert svc.sign_in("ana@example.com", PW).ra_name == "Ana"
    with pytest.raises(AuthError):
        svc.sign_in("ana@example.com", "wrong-password")


def test_ras_pick_a_calendar_color_nobody_else_on_the_staff_has(svc):
    grd = make_grd(svc)
    token = svc.create_staff_invite(grd, DEMO)
    blue, orange = "#3b6fb6", "#c98a2e"
    assert list(svc.read_link(token)["open_colors"])[:2] == [blue, orange]
    svc.join_staff(token, "Ana", "ana@example.com", PW, PW, color=blue)
    assert svc.store.ra_color_choices(DEMO) == {"Ana": blue}
    assert blue not in svc.read_link(token)["open_colors"]                        # no longer offered
    with pytest.raises(AuthError):
        svc.join_staff(token, "Brooke", "brooke@example.com", PW, PW, color=blue)  # taken
    with pytest.raises(AuthError):
        svc.join_staff(token, "Brooke", "brooke@example.com", PW, PW, color="#ff0000")  # not in the palette
    assert not svc.store.set_ra_color(DEMO, "Brooke", blue)                       # the store refuses it too
    svc.join_staff(token, "Brooke", "brooke@example.com", PW, PW, color=orange)
    colors = ra_colors(svc.store.roster(svc.store.team(DEMO)), svc.store.ra_color_choices(DEMO))
    assert colors["Ana"] == blue and colors["Brooke"] == orange
    assert len(set(colors.values())) == len(colors)                               # nobody shares a colour
    svc.remove_ra(grd, DEMO, "Ana")                                               # leaving frees the colour
    assert blue in svc.read_link(token)["open_colors"]
    svc.remove_claim(grd, DEMO, "Brooke")                                         # so does losing the account
    assert svc.store.ra_color_choices(DEMO) == {}


def test_a_name_can_be_claimed_only_once(svc):
    grd = make_grd(svc)
    token = svc.create_staff_invite(grd, DEMO)
    svc.join_staff(token, "Ana", "ana@example.com", PW, PW)
    with pytest.raises(AuthError):
        svc.join_staff(token, "Ana", "someone@example.com", PW, PW)
    assert svc.auth.find_user_id("someone@example.com") is None    # no account left behind
    with pytest.raises(AuthError):
        svc.join_staff(token, "Brooke", "ana@example.com", PW, PW)  # email already used


def test_store_refuses_a_second_claim_even_if_the_check_is_skipped(svc):
    """The database step itself is the guard, for two people pressing Join at the same moment."""
    uid1, uid2 = svc.auth.create_user("a@example.com", PW), svc.auth.create_user("b@example.com", PW)
    assert svc.store.create_ra_account(uid1, "a@example.com", DEMO, "Ana")
    assert not svc.store.create_ra_account(uid2, "b@example.com", DEMO, "Ana")
    assert svc.store.get_account(uid2) is None                       # nothing half-saved


def test_bad_join_input_is_rejected(svc):
    grd = make_grd(svc)
    token = svc.create_staff_invite(grd, DEMO)
    for args in [("Ana", "not-an-email", PW, PW), ("Ana", "a@example.com", "short", "short"),
                 ("Ana", "a@example.com", PW, PW + "x"), ("Zed", "a@example.com", PW, PW)]:
        with pytest.raises(AuthError):
            svc.join_staff(token, *args)
    assert svc.auth.users == {grd.user_id: svc.auth.users[grd.user_id]}   # only the GRD's account exists


def test_replacing_or_turning_off_the_link_stops_the_old_one(svc):
    grd = make_grd(svc)
    old = svc.create_staff_invite(grd, DEMO)
    new = svc.create_staff_invite(grd, DEMO)
    assert svc.read_link(old) is None and svc.read_link(new) is not None
    assert svc.turn_off_staff_invite(grd, DEMO) == 1
    assert svc.read_link(new) is None and svc.staff_invite(grd, DEMO) is None
    with pytest.raises(AuthError):
        svc.join_staff(new, "Ana", "ana@example.com", PW, PW)
    assert svc.read_link("made-up-token") is None


def test_expired_links_do_not_work(svc):
    token = "expired-token-for-test"
    svc.store.add_invite("staff", hash_token(token), datetime.now(timezone.utc) - timedelta(seconds=1), team_id=DEMO)
    assert svc.read_link(token) is None


def test_grds_reach_only_their_own_staffs(svc):
    grd = make_grd(svc, teams=(DEMO,))
    with pytest.raises(PermissionError):
        svc.create_staff_invite(grd, SHEEHAN)
    with pytest.raises(PermissionError):
        svc.roster_detail(grd, SHEEHAN)
    token = svc.create_staff_invite(grd, DEMO)
    ana = svc.join_staff(token, "Ana", "ana@example.com", PW, PW)
    with pytest.raises(PermissionError):
        svc.roster_detail(ana, DEMO)                                   # an RA is not a GRD


def test_grd_invite_is_single_use(svc):
    token = svc.create_grd_invite([DEMO, SHEEHAN])
    grd = svc.join_grd(token, "new.grd@example.com", PW, PW, name="Jordan Lee")
    assert grd.role == "grd" and set(grd.team_ids) == {DEMO, SHEEHAN}
    with pytest.raises(AuthError):
        svc.join_grd(token, "second@example.com", PW, PW, name="Sam Park")
    assert svc.auth.find_user_id("second@example.com") is None
    with pytest.raises(AuthError):
        svc.join_staff(token, "Ana", "x@example.com", PW, PW)       # a GRD link is not a staff link


def test_reset_link_sets_a_new_password_once(svc):
    grd = make_grd(svc)
    svc.join_staff(svc.create_staff_invite(grd, DEMO), "Ana", "ana@example.com", PW, PW)
    token = svc.create_reset_link(grd, DEMO, "Ana")
    assert svc.reset_password(token, "brand-new-pass", "brand-new-pass").ra_name == "Ana"
    assert svc.sign_in("ana@example.com", "brand-new-pass").ra_name == "Ana"
    with pytest.raises(AuthError):
        svc.sign_in("ana@example.com", PW)
    with pytest.raises(AuthError):
        svc.reset_password(token, "another-pass-1", "another-pass-1")   # used up
    with pytest.raises(AuthError):
        svc.create_reset_link(grd, DEMO, "Brooke")                     # no account yet


class FlakyAuth(FakeAuth):
    """FakeAuth whose next set_password raises `fail`, or first runs `during` (a second try arriving meanwhile)."""

    def __init__(self):
        super().__init__()
        self.fail, self.during = None, None

    def set_password(self, user_id, password):
        if self.during is not None:
            during, self.during = self.during, None
            during()
        if self.fail is not None:
            fail, self.fail = self.fail, None
            raise fail
        super().set_password(user_id, password)


@pytest.fixture
def flaky(store):  # noqa: F811
    s = AccountService(store, FlakyAuth())
    store.roster(store.team(DEMO))
    grd = make_grd(s)
    s.join_staff(s.create_staff_invite(grd, DEMO), "Ana", "ana@example.com", PW, PW)
    return s, grd


def test_reset_link_still_works_when_the_password_was_not_saved(flaky):
    svc, grd = flaky
    token = svc.create_reset_link(grd, DEMO, "Ana")
    svc.auth.fail = PasswordNotSaved("Password not accepted: too weak")
    with pytest.raises(PasswordNotSaved):
        svc.reset_password(token, "brand-new-pass", "brand-new-pass")
    assert svc.sign_in("ana@example.com", PW).ra_name == "Ana"               # password unchanged
    assert svc.read_link(token)["kind"] == "reset"                          # and the link still works
    assert svc.reset_password(token, "brand-new-pass", "brand-new-pass").ra_name == "Ana"
    assert svc.sign_in("ana@example.com", "brand-new-pass").ra_name == "Ana"
    with pytest.raises(AuthError):
        svc.reset_password(token, "another-pass-1", "another-pass-1")       # now used up


@pytest.mark.parametrize("error", [httpx.ReadTimeout("slow reply"), AuthError("Setting the password failed (502)")],
                         ids=["timeout", "server-error"])
def test_reset_link_stays_used_when_the_password_may_have_been_saved(flaky, error):
    """Supabase may have saved the password before the reply went wrong, so the link must not work a second time."""
    svc, grd = flaky
    token = svc.create_reset_link(grd, DEMO, "Ana")
    svc.auth.fail = error
    with pytest.raises(AuthError, match="may have been saved"):
        svc.reset_password(token, "brand-new-pass", "brand-new-pass")
    assert svc.read_link(token) is None


def test_a_refused_password_says_so_when_a_newer_link_replaced_this_one_meanwhile(flaky):
    svc, grd = flaky
    old = svc.create_reset_link(grd, DEMO, "Ana")
    links = []
    svc.auth.during = lambda: links.append(svc.create_reset_link(grd, DEMO, "Ana"))
    svc.auth.fail = PasswordNotSaved("Password not accepted: too weak")
    with pytest.raises(AuthError, match="replaced by a newer one"):
        svc.reset_password(old, "brand-new-pass", "brand-new-pass")
    assert svc.read_link(old) is None and svc.read_link(links[0])["kind"] == "reset"


def test_reset_link_works_once_even_with_two_tries_at_the_same_moment(flaky):
    svc, grd = flaky
    token = svc.create_reset_link(grd, DEMO, "Ana")

    def second_try():
        with pytest.raises(AuthError):
            svc.reset_password(token, "second-pass-1", "second-pass-1")
    svc.auth.during = second_try
    svc.reset_password(token, "brand-new-pass", "brand-new-pass")
    assert svc.auth.during is None                                          # the second try did run
    assert svc.sign_in("ana@example.com", "brand-new-pass").ra_name == "Ana"
    with pytest.raises(AuthError):
        svc.sign_in("ana@example.com", "second-pass-1")


def test_a_refused_password_says_so_when_the_link_could_not_be_given_back(flaky, monkeypatch):
    svc, grd = flaky
    token = svc.create_reset_link(grd, DEMO, "Ana")

    def broken(invite_id):
        raise RuntimeError("database unreachable")
    monkeypatch.setattr(svc.store, "release_invite", broken)
    svc.auth.fail = PasswordNotSaved("Password not accepted: too weak")
    with pytest.raises(AuthError, match="can't be used again"):
        svc.reset_password(token, "brand-new-pass", "brand-new-pass")
    assert svc.read_link(token) is None                                     # stays used: fails closed


def test_a_link_replaced_while_in_use_is_not_given_back(flaky):
    svc, grd = flaky
    old = svc.create_reset_link(grd, DEMO, "Ana")
    old_id = svc.store.find_invite(hash_token(old))["id"]
    assert not svc.store.release_invite(old_id)                             # not used, nothing to give back
    assert svc.store.use_invite(old_id)
    assert svc.store.release_invite(old_id) and svc.read_link(old) is not None
    assert svc.store.use_invite(old_id)
    new = svc.create_reset_link(grd, DEMO, "Ana")                           # the GRD makes another meanwhile
    assert not svc.store.release_invite(old_id)                             # the old one stays off
    assert svc.read_link(old) is None and svc.read_link(new) is not None


def test_supabase_set_password_says_when_the_password_certainly_was_not_saved():
    replies = iter([httpx.Response(422, json={"error_code": "weak_password", "msg": "too weak"}),
                    httpx.Response(429, json={"error_code": "over_request_rate_limit"}),
                    httpx.ConnectError("no network"), httpx.WriteError("connection dropped while sending"),
                    httpx.Response(502), httpx.Response(408), httpx.ReadTimeout("slow reply"),
                    httpx.Response(200, json={})])

    def handler(request):
        reply = next(replies)
        if isinstance(reply, Exception):
            raise reply
        return reply

    auth = _supabase(handler)
    for _ in range(4):                                                      # refused, rate limit, never sent (x2)
        with pytest.raises(PasswordNotSaved):
            auth.set_password("u1", PW)
    for _ in range(2):                                                      # 502, a proxy's 408: may have been saved
        with pytest.raises(AuthError) as unclear:
            auth.set_password("u1", PW)
        assert not isinstance(unclear.value, PasswordNotSaved)
    with pytest.raises(httpx.ReadTimeout):
        auth.set_password("u1", PW)
    auth.set_password("u1", PW)                                             # saved


def test_removing_a_claim_frees_the_name_and_ends_sign_in(svc):
    grd = make_grd(svc)
    token = svc.create_staff_invite(grd, DEMO)
    svc.join_staff(token, "Ana", "ana@example.com", PW, PW)
    svc.remove_claim(grd, DEMO, "Ana")
    with pytest.raises(AuthError):
        svc.sign_in("ana@example.com", PW)
    assert "Ana" in svc.read_link(token)["open_names"]
    assert svc.join_staff(token, "Ana", "ana2@example.com", PW, PW).ra_name == "Ana"


def test_removing_an_ra_from_the_roster(svc):
    grd = make_grd(svc)
    token = svc.create_staff_invite(grd, DEMO)
    svc.join_staff(token, "Brooke", "brooke@example.com", PW, PW)
    svc.remove_ra(grd, DEMO, "Brooke")
    assert "Brooke" not in svc.store.roster(svc.store.team(DEMO))
    assert "Brooke" not in svc.read_link(token)["open_names"]
    with pytest.raises(AuthError):
        svc.sign_in("brooke@example.com", PW)
    assert svc.add_ra(grd, DEMO, "  Brooke ") == "Brooke"               # brought back, unclaimed
    assert "Brooke" in svc.read_link(token)["open_names"]
    svc.add_ra(grd, DEMO, "Gia")
    assert svc.store.roster(svc.store.team(DEMO))[-1] == "Gia"


VISITOR_A, VISITOR_B = "203.0.113.7", "198.51.100.9"                  # documentation addresses (RFC 5737)


def wrong(svc, email="grd@example.com", visitor=VISITOR_A, times=1):
    for _ in range(times):
        with pytest.raises(AuthError, match="don't match"):
            svc.sign_in(email, "wrong-password", visitor=visitor)


def test_repeated_wrong_passwords_pause_that_visitor_not_the_real_user(svc):
    make_grd(svc)
    wrong(svc, times=5)
    with pytest.raises(AuthError, match="Too many"):
        svc.sign_in("grd@example.com", PW, visitor=VISITOR_A)           # even the right password waits
    assert svc.sign_in("grd@example.com", PW, visitor=VISITOR_B).role == "grd"   # the real user, elsewhere


def test_guessing_one_email_from_many_addresses_still_pauses_it(svc):
    make_grd(svc)
    for i in range(4):
        wrong(svc, visitor=f"203.0.113.{10 + i}", times=5)              # 20 in all, 5 from each address
    with pytest.raises(AuthError, match="Too many"):
        svc.sign_in("grd@example.com", PW, visitor=VISITOR_B)


def test_one_visitor_trying_many_emails_is_paused(svc):
    make_grd(svc)
    for i in range(MAX_FAILS_PER_VISITOR):
        wrong(svc, email=f"guess{i}@example.com")
    with pytest.raises(AuthError, match="Too many"):
        svc.sign_in("grd@example.com", PW, visitor=VISITOR_A)
    assert svc.sign_in("grd@example.com", PW, visitor=VISITOR_B).role == "grd"


def test_without_a_visitor_address_the_old_per_email_limit_applies(svc):
    make_grd(svc)
    wrong(svc, visitor=None, times=4)
    assert svc.sign_in("grd@example.com", PW).role == "grd"                 # a success clears those 4
    wrong(svc, visitor=None, times=5)
    with pytest.raises(SignInPaused):
        svc.sign_in("grd@example.com", PW)
    assert svc.sign_in("grd@example.com", PW, visitor=VISITOR_A).role == "grd"   # a known visitor isn't held up
    for i in range(MAX_FAILS_PER_VISITOR):
        wrong(svc, email=f"guess{i}@example.com", visitor=None, times=1)
    assert svc.sign_in("grd@example.com", PW, visitor=VISITOR_A).role == "grd"   # no per-visitor limit for "unknown"


def test_ipv6_visitors_count_by_their_64_block(svc):
    make_grd(svc)
    for i in range(5):
        wrong(svc, visitor=f"2001:db8:1:2::{i + 1}")                     # 5 addresses, one /64
    with pytest.raises(SignInPaused):
        svc.sign_in("grd@example.com", PW, visitor="2001:db8:1:2::99")
    assert svc.sign_in("grd@example.com", PW, visitor="2001:db8:1:3::1").role == "grd"


def test_wrong_passwords_stop_counting_after_the_window(svc):
    make_grd(svc)
    now = [1000.0]
    svc.clock = lambda: now[0]
    wrong(svc, times=5)
    with pytest.raises(AuthError, match="Too many"):
        svc.sign_in("grd@example.com", PW, visitor=VISITOR_A)
    now[0] += LOCKOUT_SECONDS
    assert svc.sign_in("grd@example.com", PW, visitor=VISITOR_A).role == "grd"
    assert svc._failures == {}                                          # nothing kept for old attempts


def test_signing_in_clears_only_that_visitors_count(svc):
    make_grd(svc)
    wrong(svc, times=4)
    wrong(svc, visitor=VISITOR_B, times=4)
    svc.sign_in("grd@example.com", PW, visitor=VISITOR_A)
    assert ("visitor-email", VISITOR_A, "grd@example.com") not in svc._failures
    assert len(svc._failures[("visitor-email", VISITOR_B, "grd@example.com")]) == 4
    assert len(svc._failures[("email", "grd@example.com")]) == 8        # other visitors' guesses still count


def test_memory_for_wrong_passwords_is_capped_but_keeps_limits_in_force(svc, monkeypatch):
    make_grd(svc)
    monkeypatch.setattr("accounts.service.MAX_TRACKED", 30)
    for i in range(4):
        wrong(svc, visitor=f"203.0.113.{100 + i}", times=5)              # grd@ reaches its limit of 20
    for i in range(60):                                                  # then a flood of made-up emails
        wrong(svc, email=f"guess{i}@example.com", visitor=f"203.0.113.{i}")
    assert len(svc._failures) <= 30
    assert ("email", "guess59@example.com") in svc._failures           # the newest are kept
    with pytest.raises(SignInPaused):                                    # and the flood didn't lift grd@'s limit
        svc.sign_in("grd@example.com", PW, visitor=VISITOR_B)


def test_a_flood_of_made_up_emails_keeps_a_real_emails_count_below_its_limit(svc, monkeypatch):
    make_grd(svc)
    monkeypatch.setattr("accounts.service.MAX_TRACKED", 30)
    for i in range(4):
        wrong(svc, visitor=f"203.0.113.{100 + i}", times=4 if i < 3 else 1)   # grd@ at 13 of 20
    for i in range(60):
        wrong(svc, email=f"guess{i}@example.com", visitor=f"203.0.113.{i}")
    assert len(svc._failures[("email", "grd@example.com")]) == 13


def test_ipv4_written_as_ipv6_counts_as_that_ipv4_visitor(svc):
    make_grd(svc)
    wrong(svc, visitor="::ffff:203.0.113.7", times=5)
    with pytest.raises(SignInPaused):
        svc.sign_in("grd@example.com", PW, visitor=VISITOR_A)              # the same visitor, 203.0.113.7
    assert svc.sign_in("grd@example.com", PW, visitor="::ffff:198.51.100.9").role == "grd"


# Public DNS resolvers stand in for visitors here: documentation addresses (RFC 5737) aren't public.
@pytest.mark.parametrize("forwarded, peer, expected", [
    # Connect Cloud, as seen on the live app: the visitor, the Fastly server, then private hops
    ("1.1.1.1, 151.101.45.121, 10.0.0.1, 10.0.0.2, 100.64.0.1, 10.0.0.3, 10.0.0.4", "10.0.0.5", "1.1.1.1"),
    ("9.9.9.9, 1.1.1.1, 151.101.45.121, 10.0.0.1", None, "1.1.1.1"),  # a made-up entry on the left is ignored
    ("2606:4700::1, 2a04:4e42::1, 10.0.0.1", None, "2606:4700::1"),  # IPv6 visitor, IPv6 Fastly server
    ("9.9.9.9, 151.101.1.1, 151.101.45.121, 10.0.0.1", None, "151.101.1.1"),  # through the visitor's own Fastly
    ("151.101.45.121, 10.0.0.1", None, None),                 # only the Fastly server: no visitor address
    ("10.0.0.9, 151.101.45.121, 10.0.0.1", None, None),
    # Without a Fastly hop: the rightmost public entry
    ("1.1.1.1", "10.0.0.5", "1.1.1.1"),
    ("1.1.1.1, 10.1.2.3, 172.16.0.4", "10.0.0.5", "1.1.1.1"),
    ("9.9.9.9, 1.1.1.1, 10.1.2.3", "10.0.0.5", "1.1.1.1"),
    ("1.1.1.1:51234", None, "1.1.1.1"),
    ("[2001:db8::1]:443, 10.0.0.1", None, None),              # documentation IPv6 isn't public
    ("2606:4700::1", None, "2606:4700::1"),
    ("::ffff:1.1.1.1, 10.0.0.1", None, "1.1.1.1"),            # IPv4 written as IPv6 is the IPv4 address
    ("::ffff:10.0.0.1", None, None),
    ("not-an-address, 1.1.1.1, 100.64.0.1", None, "1.1.1.1"), # shared (CGNAT) space isn't public
    (None, "1.1.1.1", "1.1.1.1"),                              # no proxy: the connection itself
    ("10.1.2.3", "9.9.9.9", None),                             # with the header, never the connection: uvicorn may
                                                               # have set it from the header's made-up left entry
    (None, "127.0.0.1", None),                                 # local runs
    ("", None, None),
])
def test_visitor_address_is_the_entry_fastly_or_the_last_proxy_added(forwarded, peer, expected):
    assert visitor_address(forwarded, peer) == expected


def _supabase(handler, key="sb_secret_test"):
    auth = SupabaseAuth("https://example.supabase.co", key)
    auth.client.close()
    auth.client = httpx.Client(headers=auth.client.headers, transport=httpx.MockTransport(handler))
    return auth


def test_supabase_sign_in_passes_on_the_visitor_and_explains_its_rate_limit():
    seen = []

    def handler(request):
        seen.append(request.headers.get("sb-forwarded-for"))
        if len(seen) == 1:
            return httpx.Response(200, json={"user": {"id": "u1"}})
        return httpx.Response(429, json={"error_code": "over_request_rate_limit"})

    auth = _supabase(handler)
    assert auth.sign_in("ana@example.com", PW, VISITOR_A) == "u1"
    with pytest.raises(AuthError, match="Signing in failed: too many requests right now"):
        auth.sign_in("ana@example.com", PW)
    assert seen == [VISITOR_A, None]                                     # no header without an address
    legacy = _supabase(lambda r: seen.append(r.headers.get("sb-forwarded-for")) or httpx.Response(400),
                       key="eyJlegacy")
    assert legacy.sign_in("ana@example.com", PW, VISITOR_A) is None
    assert seen[-1] is None                                              # legacy keys can't forward addresses


def test_admin_account_is_set_up_with_a_one_time_link(svc):
    uid, token = svc.create_admin("Admin@Example.com", name="Pat Admin")
    admin = svc.identity(uid)
    assert admin.name == "Pat Admin"
    assert admin.role == "admin" and admin.is_grd and len(admin.team_ids) == 16     # sees every staff
    with pytest.raises(AuthError):
        svc.sign_in("admin@example.com", PW)                    # the first password is random, never shown
    assert svc.reset_password(token, PW, PW).role == "admin"
    assert svc.sign_in("admin@example.com", PW).role == "admin"
    assert svc.read_link(token) is None                          # the link works once
    uid2, token2 = svc.create_admin("admin@example.com")         # running it again: same account, new link
    assert uid2 == uid and svc.read_link(token2)["kind"] == "reset"
    make_grd(svc)
    with pytest.raises(ValueError):
        svc.create_admin("grd@example.com")                      # a GRD can't be turned into the admin this way


def test_admin_invites_a_grd_who_picks_their_staff(svc):
    uid, _ = svc.create_admin("admin@example.com")
    admin = svc.identity(uid)
    token = svc.admin_grd_invite(admin)
    link = svc.read_link(token)
    assert link["kind"] == "grd" and link["team_ids"] == []
    with pytest.raises(AuthError):
        svc.join_grd(token, "new.grd@example.com", PW, PW, name="Jordan Lee")                  # must pick a staff
    with pytest.raises(AuthError):
        svc.join_grd(token, "new.grd@example.com", PW, PW, staff="atlantis", name="Jordan Lee")
    for blank in ("", "   ", "x" * 81):                                                        # must give a name
        with pytest.raises(AuthError):
            svc.join_grd(token, "new.grd@example.com", PW, PW, staff="east-sheehan", name=blank)
    assert svc.auth.find_user_id("new.grd@example.com") is None
    grd = svc.join_grd(token, "new.grd@example.com", PW, PW, staff="east-sheehan", name="  Jordan   Lee ")
    assert grd.role == "grd" and grd.team_ids == ("east-sheehan",)                  # one staff, not the whole area
    assert grd.name == "Jordan Lee"
    with pytest.raises(AuthError):
        svc.join_grd(token, "other@example.com", PW, PW, staff="east-sheehan", name="Sam Park")  # single use

    ov = svc.grd_overview(admin)
    row = next(a for a in ov["accounts"] if a["email"] == "new.grd@example.com")
    assert row["staffs"] == ["Sheehan Staff (East Campus)"] and row["display_name"] == "Jordan Lee"
    assert svc.area_staffs("East Campus") == {"east-good-counsel": "Good Counsel Staff", "east-sheehan": "Sheehan Staff",
                                               "east-sullivan": "Sullivan Staff"}
    assert ov["invites"][0]["state"] == "used"
    assert "Demo Campus" in svc.areas() and "Demo Campus" not in svc.areas(real_only=True)  # not offered at sign-up
    token = svc.admin_grd_invite(admin)
    with pytest.raises(AuthError):
        svc.join_grd(token, "other@example.com", PW, PW, staff=DEMO, name="Sam Park")   # the demo staff can't be picked

    svc.set_grd_staff(admin, grd.user_id, "main-st-marys")
    assert svc.identity(grd.user_id).team_ids == ("main-st-marys",)
    with pytest.raises(AuthError):
        svc.set_grd_staff(admin, grd.user_id, "atlantis")
    svc.remove_grd(admin, grd.user_id)
    assert svc.identity(grd.user_id) is None
    with pytest.raises(AuthError):
        svc.remove_grd(admin, uid)                               # the admin can't remove itself


def test_only_the_admin_manages_grds(svc):
    uid, _ = svc.create_admin("admin@example.com")
    admin = svc.identity(uid)
    grd = make_grd(svc)
    for action in (lambda: svc.admin_grd_invite(grd), lambda: svc.grd_overview(grd),
                   lambda: svc.set_grd_staff(grd, grd.user_id, "main-st-marys"),
                   lambda: svc.remove_grd(grd, grd.user_id)):
        with pytest.raises(PermissionError):
            action()
    token = svc.admin_grd_invite(admin)
    inv = svc.read_link(token)
    assert svc.turn_off_grd_invite(admin, inv["id"])
    assert svc.read_link(token) is None
    assert not svc.turn_off_grd_invite(admin, inv["id"])          # already off
    assert svc.grd_overview(admin)["invites"][0]["state"] == "turned off"


def test_admin_sees_and_removes_ra_accounts_after_their_grd_is_gone(svc):
    uid, _ = svc.create_admin("admin@example.com")
    admin = svc.identity(uid)
    grd = make_grd(svc)
    token = svc.create_staff_invite(grd, DEMO)
    ana = svc.join_staff(token, "Ana", "ana@example.com", PW, PW)
    brooke = svc.join_staff(token, "Brooke", "brooke@example.com", PW, PW)
    svc.remove_grd(admin, grd.user_id)                                  # the staff has no GRD now

    seen = {a["name"]: a for a in svc.ra_overview(admin)}
    assert set(seen) == {"Ana", "Brooke"}
    assert seen["Ana"]["email"] == "ana@example.com" and seen["Ana"]["staff"].startswith("Demo Hall Staff")

    svc.admin_remove_ra(admin, ana.user_id)                             # sign-in only: the name stays, free again
    with pytest.raises(AuthError):
        svc.sign_in("ana@example.com", PW)
    assert "Ana" in svc.store.roster(svc.store.team(DEMO))
    assert "Ana" in svc.read_link(token)["open_names"]

    svc.admin_remove_ra(admin, brooke.user_id, off_roster=True)         # off the roster too
    with pytest.raises(AuthError):
        svc.sign_in("brooke@example.com", PW)
    assert "Brooke" not in svc.store.roster(svc.store.team(DEMO))
    assert svc.ra_overview(admin) == []
    with pytest.raises(AuthError):
        svc.admin_remove_ra(admin, brooke.user_id)                      # already gone


def test_only_the_admin_sees_or_removes_ra_accounts(svc):
    grd = make_grd(svc)
    token = svc.create_staff_invite(grd, DEMO)
    ana = svc.join_staff(token, "Ana", "ana@example.com", PW, PW)
    for w in (grd, ana):
        with pytest.raises(PermissionError):
            svc.ra_overview(w)
        with pytest.raises(PermissionError):
            svc.admin_remove_ra(w, ana.user_id)
    assert svc.sign_in("ana@example.com", PW).ra_name == "Ana"


def test_replacing_an_ra_gives_the_new_ra_a_one_time_link_for_the_spot(svc):
    grd = make_grd(svc)
    token = svc.create_staff_invite(grd, DEMO)
    svc.join_staff(token, "Ana", "ana@example.com", PW, PW)
    out = svc.replace_ra(grd, DEMO, "Ana", "  Gia ")
    assert out["name"] == "Gia"
    with pytest.raises(AuthError):
        svc.sign_in("ana@example.com", PW)                              # the leaving RA's account is gone
    roster = svc.store.roster(svc.store.team(DEMO))
    assert "Gia" in roster and "Ana" not in roster
    link = svc.read_link(out["token"])
    assert link["kind"] == "claim" and link["open_names"] == ["Gia"]
    gia = svc.join_staff(out["token"], "Gia", "gia@example.com", PW, PW)
    assert (gia.ra_team, gia.ra_name) == (DEMO, "Gia")
    assert svc.read_link(out["token"]) is None                          # works once

    with pytest.raises(AuthError):
        svc.replace_ra(grd, DEMO, "Gia", "Ana")                         # a name the staff had before
    again = svc.replace_ra(grd, DEMO, "Gia", "Gia")                     # same name: only a fresh sign-in
    with pytest.raises(AuthError):
        svc.sign_in("gia@example.com", PW)
    assert "Gia" in svc.store.roster(svc.store.team(DEMO))
    assert svc.join_staff(again["token"], "Gia", "gia2@example.com", PW, PW).ra_name == "Gia"

    other = make_grd(svc, teams=(SHEEHAN,), email="other@example.com")
    with pytest.raises(PermissionError):
        svc.replace_ra(other, DEMO, "Brooke", "Hugo")                   # not their staff


def test_admin_deletes_grd_invite_rows(svc):
    uid, _ = svc.create_admin("admin@example.com")
    admin = svc.identity(uid)
    open_token, used_token = svc.admin_grd_invite(admin), svc.admin_grd_invite(admin)
    grd = svc.join_grd(used_token, "g@example.com", PW, PW, staff=SHEEHAN, name="Gail")
    ids = {i["state"]: i["id"] for i in svc.grd_overview(admin)["invites"]}
    assert svc.delete_grd_invite(admin, ids["used"])
    assert svc.identity(grd.user_id).team_ids == (SHEEHAN,)            # the GRD who joined with it stays
    assert svc.delete_grd_invite(admin, ids["open"])
    assert svc.read_link(open_token) is None                            # an open link stops working
    assert svc.grd_overview(admin)["invites"] == []
    assert not svc.delete_grd_invite(admin, ids["open"])                # already gone
    with pytest.raises(PermissionError):
        svc.delete_grd_invite(grd, ids["open"])


def test_admin_ra_list_carries_each_accounts_area(svc):
    uid, _ = svc.create_admin("admin@example.com")
    admin = svc.identity(uid)
    grd = make_grd(svc)
    svc.join_staff(svc.create_staff_invite(grd, DEMO), "Ana", "ana@example.com", PW, PW)
    (row,) = svc.ra_overview(admin)
    assert (row["area"], row["team_id"]) == ("Demo Campus", DEMO)
