"""Admin tasks from the command line. Run from the app folder; needs DATABASE_URL, SUPABASE_URL and
SUPABASE_SECRET_KEY in .env. Day to day, the admin makes GRD invite links on the app's Admin tab instead.

    python db/admin.py admin EMAIL [--name NAME]  # make the admin account (or a new set-password link for it)
    python db/admin.py demo-accounts              # (re)create the demo GRD and demo RA (Demo Hall Staff), new passwords
    python db/admin.py grd-invite [STAFF_ID ...]  # single-use GRD invite link (14 days); no ids = GRD picks their staff
    python db/admin.py demo-fill STAFF_ID on|off  # made-up availability for this staff's missing submissions

The demo accounts are shared privately (for example with Residence Life), so their passwords go only to
data/private/demo_accounts.md (gitignored), never to the repo. They reach only Demo Hall Staff, a made-up staff in the
made-up Demo Campus area, so real staffs can go live while the demo stays available. GRD invite links are for real GRDs,
so they go only to data/private/ (gitignored) and are never printed.
"""
from __future__ import annotations

import argparse
import secrets
import sys
from datetime import datetime
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from accounts import AccountService, SupabaseAuth, supabase_settings  # noqa: E402
from stores import DEMO_TEAM, database_url  # noqa: E402
from stores.postgres import PostgresStore  # noqa: E402

PRIVATE = APP_DIR / "data" / "private"
DEMO_FILE = PRIVATE / "demo_accounts.md"
LIVE_URL = "https://01a26296-2474-ba73-1385-dae0165d1d83.share.connect.posit.cloud/"
DEMO_GRD = "grd.demo@example.com"       # example.com is reserved for examples: no real inbox
DEMO_RA = "ra.demo@example.com"
DEMO_RA_NAME = "Ana"


def connect() -> AccountService:
    url, settings = database_url(), supabase_settings()
    if not url or not settings:
        sys.exit("Needs DATABASE_URL, SUPABASE_URL and SUPABASE_SECRET_KEY in .env (see db/README.md).")
    return AccountService(PostgresStore(url), SupabaseAuth(*settings))


def write_demo_file(grd_pw: str, ra_pw: str, staff: str, area: str) -> None:
    DEMO_FILE.parent.mkdir(parents=True, exist_ok=True)
    DEMO_FILE.write_text(
        f"# Demo accounts\n\nMade {datetime.now():%Y-%m-%d}. Sign in at {LIVE_URL}\n\n"
        "These accounts are for demos. Share them only privately, for example with Residence Life by email, and never "
        f"put this file in the repo. They reach only {staff} in the {area} area, which is made up, with made-up RAs. "
        "Real staffs never appear in them. Anyone using them can change the demo data; `python db/admin.py "
        "demo-accounts` resets both accounts with new passwords (then share the new ones privately again).\n\n"
        "| Role | Email | Password | Sees |\n|---|---|---|---|\n"
        f"| GRD | {DEMO_GRD} | {grd_pw} | {staff}, {area} (made-up RAs) |\n"
        f"| RA | {DEMO_RA} | {ra_pw} | {DEMO_RA_NAME}, {staff} (made-up) |\n\n"
        "The GRD can run the optimizer, publish, write the AI summary, and use Team setup (roster, invite link, reset "
        "links). The RA marks availability and sees the published calendar.\n",
        encoding="utf-8")


def new_password() -> str:
    return secrets.token_urlsafe(12)       # 16 characters


def remove_if_present(svc: AccountService, email: str) -> None:
    acct = svc.store.account_by_email(email)
    user_id = acct["user_id"] if acct else svc.auth.find_user_id(email)
    if user_id:
        svc.auth.delete_user(user_id)
        svc.store.delete_account(user_id)


def demo_accounts(svc: AccountService) -> None:
    team = next((t for t in svc.store.teams() if t["id"] == DEMO_TEAM), None)
    if team is None:
        sys.exit(f"{DEMO_TEAM} isn't in the database yet. Run python db/setup.py first.")
    if not team.get("demo_fill"):
        sys.exit(f"{DEMO_TEAM} no longer uses demo data, so the demo RA can't be made there.")
    svc.store.roster(team)                                         # make sure the demo roster exists
    for email in (DEMO_GRD, DEMO_RA):
        remove_if_present(svc, email)
    claimed = next(r for r in svc.store.roster_detail(DEMO_TEAM) if r["name"] == DEMO_RA_NAME)
    if claimed["user_id"]:                                         # someone else claimed Ana: free the name
        svc.auth.delete_user(claimed["user_id"])
        svc.store.delete_account(claimed["user_id"])

    grd_pw, ra_pw = new_password(), new_password()
    gid = svc.auth.create_user(DEMO_GRD, grd_pw)
    if not svc.store.create_grd_account(gid, DEMO_GRD, [DEMO_TEAM], display_name="Demo GRD"):
        svc.auth.delete_user(gid)
        sys.exit("Couldn't save the demo GRD account.")
    rid = svc.auth.create_user(DEMO_RA, ra_pw)
    if not svc.store.create_ra_account(rid, DEMO_RA, DEMO_TEAM, DEMO_RA_NAME):
        svc.auth.delete_user(rid)
        sys.exit("Couldn't save the demo RA account.")

    write_demo_file(grd_pw, ra_pw, team["name"], team["area"])
    print(f"Demo GRD and demo RA created. Emails and passwords are in {DEMO_FILE.relative_to(APP_DIR)}")


def admin_account(svc: AccountService, email: str, base_url: str, name: str | None = None) -> None:
    """The admin's account. Its first password is random and never shown; the admin opens the one-time link (24
    hours) to set their own. The link goes only to data/private/ (gitignored) and is never printed."""
    _, token = svc.create_admin(email, name)
    PRIVATE.mkdir(parents=True, exist_ok=True)
    out = PRIVATE / "admin_link.md"
    out.write_text(f"Admin set-password link, made {datetime.now():%Y-%m-%d %H:%M}, works once within 24 hours:\n\n"
                   f"{base_url.rstrip('/')}/?reset={token}\n", encoding="utf-8")
    print(f"Admin account ready. Open the one-time link in {out.relative_to(APP_DIR)} to set its password.")


def grd_invite(svc: AccountService, staff_ids: list[str], base_url: str) -> None:
    token = svc.create_grd_invite(staff_ids)
    PRIVATE.mkdir(parents=True, exist_ok=True)
    out = PRIVATE / "grd_invites.md"
    with out.open("a", encoding="utf-8") as f:
        f.write(f"- {datetime.now():%Y-%m-%d %H:%M}, for {', '.join(staff_ids) or 'the staff the GRD picks'}, "
                f"single use, 14 days: {base_url.rstrip('/')}/?join={token}\n")
    print(f"GRD invite link written to {out.relative_to(APP_DIR)}. Send it to the GRD yourself.")


def demo_fill(svc: AccountService, staff_id: str, on: bool) -> None:
    svc.store.team(staff_id)                                       # fails if the id is unknown
    with svc.store.pool.connection() as conn:
        conn.execute(svc.store._q("update {s}.staffs set demo_fill = %s where id = %s"), (on, staff_id))
    print(f"Demo availability for {staff_id}: {'on' if on else 'off'}.")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("admin")
    a.add_argument("email")
    a.add_argument("--name", help="the admin's own name, shown in the app")
    a.add_argument("--url", default=LIVE_URL)
    sub.add_parser("demo-accounts")
    g = sub.add_parser("grd-invite")
    g.add_argument("staff_ids", nargs="*")
    g.add_argument("--url", default=LIVE_URL)
    d = sub.add_parser("demo-fill")
    d.add_argument("staff_id")
    d.add_argument("state", choices=["on", "off"])
    args = p.parse_args()
    svc = connect()
    try:
        if args.cmd == "admin":
            admin_account(svc, args.email, args.url, args.name)
        elif args.cmd == "demo-accounts":
            demo_accounts(svc)
        elif args.cmd == "grd-invite":
            grd_invite(svc, args.staff_ids, args.url)
        else:
            demo_fill(svc, args.staff_id, args.state == "on")
    finally:
        svc.store.close()


if __name__ == "__main__":
    main()
