"""Tests for accounts, invite links and permissions. Each runs against the in-memory store, and against Supabase
Postgres (a throwaway schema) when DATABASE_URL is set. Passwords are checked by FakeAuth, an in-memory stand-in for
Supabase Auth, so these tests never create real accounts.

Run from the app folder:  python -m pytest -q
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from accounts import AccountService, AuthError, FakeAuth  # noqa: E402
from accounts.service import hash_token  # noqa: E402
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


def test_repeated_wrong_passwords_lock_the_email_for_a_while(svc):
    make_grd(svc)
    for _ in range(5):
        with pytest.raises(AuthError):
            svc.sign_in("grd@example.com", "wrong-password")
    with pytest.raises(AuthError, match="Too many"):
        svc.sign_in("grd@example.com", PW)                           # even the right password waits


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
