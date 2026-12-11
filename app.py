"""RA Duty Scheduler: Shiny for Python app.

Everyone signs in. What a person sees depends on their account:
- GRD: build schedule (pick staff and month, set a target date and track submissions, enter availability for an RA,
  run the OR-Tools optimizer, review the calendar, fairness table and rule checks, lock or block RA-nights and re-run,
  ask Groq for a summary, publish, then edit the published calendar for swaps), enter the fairness starting point,
  and team setup (roster, invite link, reset links).
- RA: mark their own availability for a month and see the published calendar.
- Invite links (?join=...) and reset links (?reset=...) open a join or set-password form instead of sign-in.

Data lives in Supabase Postgres and sign-in in Supabase Auth when configured (see db/README.md). With neither, the
app runs in local demo mode: data in memory, and two buttons sign in as a demo GRD or demo RA. All RA names in the
demo are made up. Every permission check happens on the server, not in the page.

Run locally from this folder:  shiny run app.py --reload
"""
from __future__ import annotations

import ipaddress
import logging
import secrets
import time
from datetime import date, datetime
from pathlib import Path
from urllib.parse import parse_qs

from shiny import App, reactive, render, req, ui

from accounts import AccountService, AuthError, FakeAuth, make_auth
from accounts.service import parse_address, visitor_address
from scheduler.catalog import missing_setup
from scheduler.explain import build_facts, write_note
from scheduler.ledger import check_rules
from scheduler.model import AVAILABLE, PREFERRED, UNAVAILABLE, LockConflict, category
from stores import CAMPUS, DEMO_STAFF_SIZE, DEMO_TEAM, EXTRA_WEEKEND, MONTHS, make_store, month_label
from stores.base import LOCAL_TZ, START, academic_year, fmt_time, prev_ym, semester_of, start_balances
from ui_helpers import CSS, DAY_NAMES, POLISH_CSS, availability_html, calendar_html, ra_colors, tick

STORE = make_store()
AUTH = make_auth()                      # Supabase Auth, or None in local demo mode
LOCAL_MODE = AUTH is None
ACCOUNTS = AccountService(STORE, AUTH or FakeAuth())

# Refused sign-ins go to the server log (Connect Cloud's Logs panel), with the visitor's address but never the email.
SIGN_IN_LOG = logging.getLogger("duty.sign_in")
if not SIGN_IN_LOG.handlers:                     # once, even when --reload imports this module again
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(name)s %(levelname)s: %(message)s"))
    SIGN_IN_LOG.addHandler(_handler)
    SIGN_IN_LOG.setLevel(logging.INFO)
    SIGN_IN_LOG.propagate = False
SIGN_IN_LOG_LINES = 60                   # at most this many lines per 10 minutes, so a flood can't bury the log
_sign_in_log_window = {"start": float("-inf"), "lines": 0, "dropped": 0}


CLIENT_IP_HEADERS = ("x-real-ip", "cf-connecting-ip", "true-client-ip", "x-client-ip", "x-envoy-external-address",
                     "fly-client-ip", "fastly-client-ip", "x-appengine-user-ip", "forwarded")


def forwarding_check(headers) -> str:
    """TEMPORARY (S1 follow-up, listed under S1 in the setup checklist): what Connect Cloud's proxies send, to find
    the entry a visitor can't fake. Each X-Forwarded-For entry with its kind, read as visitor_address reads it; the
    request's header names (no values); and the values of the usual headers that some platforms set to the visitor's
    address. Visitors can send any of these, so each value is cut short. Remove once the rule is settled."""
    def short(value: str) -> str:
        return value if len(value) <= 64 else value[:64] + "..."

    def kind(address) -> str:
        if address is None:
            return "not an address"
        if address.is_global:
            return "public"
        if address in ipaddress.ip_network("100.64.0.0/10"):
            return "shared"
        return "private" if address.is_private else "other"

    entries = [e for e in ", ".join(headers.getlist("x-forwarded-for")).split(",") if e.strip()]
    marked = [f"{short(e.strip())} ({kind(parse_address(e))})" for e in entries[:12]]
    if len(entries) > 12:
        marked.append(f"and {len(entries) - 12} more")
    names = sorted({short(k.lower()) for k in headers.keys()})[:60]
    extra = {h: short(headers.get(h)) for h in CLIENT_IP_HEADERS if h in headers}
    return (f"X-Forwarded-For = {' | '.join(marked) or '(none)'}; header names = {names}; other = {extra}")


def log_refused_sign_in(msg: str, *args) -> None:
    """Log one refused sign-in, unless this 10-minute window already has SIGN_IN_LOG_LINES. The number left out is
    logged at the first refused sign-in after the window ends (so after a burst that stops, it shows up late)."""
    w, now = _sign_in_log_window, time.monotonic()
    if now - w["start"] >= 600:
        if w["dropped"]:
            SIGN_IN_LOG.warning("%d more refused sign-ins in the last 10 minutes weren't logged", w["dropped"])
        w.update(start=now, lines=0, dropped=0)
    if w["lines"] < SIGN_IN_LOG_LINES:
        w["lines"] += 1
        SIGN_IN_LOG.warning(msg, *args)
    else:
        w["dropped"] += 1

AREA_ORDER = [a["name"] for a in CAMPUS["areas"]]
# Only staffs with both coverage counts can be scheduled; the rest are listed as not ready on the GRD tab.
READY_TEAMS = [t for t in STORE.teams() if not missing_setup(t)]
MONTH_CHOICES = {ym: month_label(ym) for ym in MONTHS}
MARK_CHOICES = {PREFERRED: "Preferred", AVAILABLE: "Available", UNAVAILABLE: "Unavailable"}
REFRESH_SECONDS = 10    # GRD views re-read rosters, links and submissions, to show what RAs did in their own sessions

LOCAL_USERS: dict[str, str] = {}
if LOCAL_MODE:                          # demo accounts that exist only in this process, for local testing
    STORE.roster(STORE.team(DEMO_TEAM))
    _gid = ACCOUNTS.auth.create_user("grd@local.test", secrets.token_urlsafe(16))
    STORE.create_grd_account(_gid, "grd@local.test", [t["id"] for t in STORE.teams()], display_name="Demo GRD")
    _rid = ACCOUNTS.auth.create_user("ana@local.test", secrets.token_urlsafe(16))
    STORE.create_ra_account(_rid, "ana@local.test", DEMO_TEAM, "Ana")
    _aid = ACCOUNTS.auth.create_user("admin@local.test", secrets.token_urlsafe(16))
    STORE.create_grd_account(_aid, "admin@local.test", [], role="admin", display_name="Demo Admin")
    LOCAL_USERS = {"grd": _gid, "ra": _rid, "admin": _aid}

FONTS = ("https://fonts.googleapis.com/css2?family=Instrument+Sans:wght@400;500;600"
         "&family=Montserrat:wght@500;600&display=swap")
APP_CSS = """
.app-bar { display:flex; justify-content:space-between; align-items:center; margin:0 -12px 16px; padding:10px 24px; }
.app-bar .who { margin-left:auto; }
.auth-card { max-width:460px; margin:32px auto; }
.link-box { display:flex; gap:8px; }
.target-row .form-group { margin-bottom:0; }
.start-table .form-group { margin-bottom:0; }
.start-table td { vertical-align:middle; }
"""
APP_JS = """
Shiny.addCustomMessageHandler('clean_url', function(m) { history.replaceState(null, '', location.pathname); });
document.addEventListener('click', function(e) {
  var c = e.target.closest('.cal.edit .chip[data-ra]');
  if (c) { Shiny.setInputValue('chip_pick', {ra: c.dataset.ra, date: c.dataset.date}, {priority: 'event'}); }
});
document.addEventListener('click', function(e) {
  var td = e.target.closest('.cal.pick td[data-date]');
  if (td) { Shiny.setInputValue('day_pick', td.dataset.date, {priority: 'event'}); }
});
document.addEventListener('keydown', function(e) {
  if ((e.key === 'Enter' || e.key === ' ') && e.target.matches('.cal .chip[data-ra], .cal.pick td[data-date]')) {
    e.preventDefault(); e.target.click();
  }
});
// Busy state: a button with data-busy-label spins and names the work, and the area named in data-busy-target dims
// under a shimmer, until the server is idle again.
$(document).on('click', '[data-busy-label]', function() {
  var b = $(this);
  b.addClass('is-busy');
  if (b.data('busy-target')) { $(b.data('busy-target')).addClass('is-busy-area'); }
});
$(document).on('shiny:idle', function() {
  $('.is-busy').removeClass('is-busy');
  $('.is-busy-area').removeClass('is-busy-area');
});
function copyField(id) {
  var el = document.getElementById(id); el.select();
  if (navigator.clipboard) { navigator.clipboard.writeText(el.value); }
}
"""

app_ui = ui.page_fluid(
    ui.head_content(ui.tags.link(rel="stylesheet", href=FONTS), ui.tags.style(CSS + APP_CSS + POLISH_CSS),
                    ui.tags.title("RA Duty Scheduler")),
    ui.tags.nav(ui.span(ui.tags.img(src="v-logo.png", alt="Villanova", width="94", height="84", class_="brand-logo"),
                        "RA Duty Scheduler", class_="navbar-brand"), ui.output_ui("whoami"),
                class_="navbar app-bar"),
    ui.output_ui("page"),
    ui.div("Built for Villanova Residence Life. Sign-in photo: ",
           ui.tags.a("Villanova University panorama", href="https://commons.wikimedia.org/wiki/"
                     "File:Villanova_University_A_panoramic_shot.jpg", target="_blank", rel="noopener"),
           " by Alertjean, ", ui.tags.a("CC BY 3.0", href="https://creativecommons.org/licenses/by/3.0/",
                                        target="_blank", rel="noopener"),
           ", resized and tinted. Background photo: ",
           ui.tags.a("St. Thomas of Villanova Church", href="https://commons.wikimedia.org/wiki/"
                     "File:Villanova_University_Kyrka.jpg", target="_blank", rel="noopener"),
           " by Sofia j, ", ui.tags.a("CC BY-SA 4.0", href="https://creativecommons.org/licenses/by-sa/4.0/",
                                      target="_blank", rel="noopener"),
           ", resized and tinted.", class_="app-footer"),
    ui.tags.script(APP_JS),
)


def team_colors(team: dict, ras: list[str]) -> dict[str, str]:
    """Each RA's calendar colour: the one they picked when they joined, else a free one in roster order."""
    return ra_colors(ras, STORE.ra_color_choices(team["id"]))


def field_id(d, prefix):
    return f"{prefix}_{d:%Y%m%d}"


def mark_grid(dates, cov, selected, prefix):
    """A month grid with a Preferred/Available/Unavailable select on every open night. Break nights aren't asked."""
    cells = [ui.tags.td(class_="out") for _ in range((dates[0].weekday() + 1) % 7)]
    rows = []
    for d in dates:
        if cov[d] == 0:
            cells.append(ui.tags.td(ui.div(str(d.day), class_="day"),
                                    ui.div("Break, scheduled separately", class_="brk-label"), class_="brk"))
        else:
            cells.append(ui.tags.td(
                ui.div(str(d.day), class_="day"),
                ui.input_select(field_id(d, prefix), "", MARK_CHOICES, selected=selected.get(d, AVAILABLE)),
                class_="wkend" if category(d, EXTRA_WEEKEND) == "weekend" else "",
            ))
        if len(cells) == 7:
            rows.append(ui.tags.tr(*cells))
            cells = []
    if cells:
        rows.append(ui.tags.tr(*cells, *[ui.tags.td(class_="out") for _ in range(7 - len(cells))]))
    head = ui.tags.tr(*[ui.tags.th(n) for n in DAY_NAMES])
    return ui.tags.table(ui.tags.thead(head), ui.tags.tbody(*rows), class_="cal raform")


# ---------------- page layouts ----------------
def signin_ui(note=None):
    parts = [
        ui.h4("Sign in"),
        *([note] if note else []),
        ui.input_text("si_email", "Email", autocomplete="username", width="100%"),
        ui.input_password("si_pw", "Password", width="100%"),
        ui.input_action_button("si_btn", "Sign in", class_="btn-primary w-100"),
        ui.output_ui("auth_msg"),
        ui.p(ui.tags.small("New here? Open the invite link your GRD shared. Forgot your password? Ask your GRD for a "
                           "reset link."), class_="text-muted mt-3 mb-0"),
    ]
    if LOCAL_MODE:
        parts += [ui.hr(), ui.p(ui.tags.small("Local demo mode: no database, data is lost on restart."),
                                class_="text-muted mb-2"),
                  ui.div(ui.input_action_button("local_admin", "Demo admin", class_="btn-outline-secondary btn-sm"),
                         ui.input_action_button("local_grd", "Demo GRD", class_="btn-outline-secondary btn-sm"),
                         ui.input_action_button("local_ra", "Demo RA (Ana)", class_="btn-outline-secondary btn-sm"),
                         class_="d-flex gap-2")]
    return ui.card(ui.card_body(*parts), class_="auth-card")


def auth_page(card):
    """Sign-in, join and reset forms sit beside a brand panel: what the app does, and a small duty calendar."""
    return ui.div(ui.div(brand_panel(), ui.div(card, class_="auth-form"), class_="auth-split"), class_="auth-scene")


def brand_panel():
    # A decorative month: four weeks, a blue or white bar for each RA on duty (two on Friday and Saturday nights).
    cells = [ui.div(d, class_="dn") for d in ("S", "M", "T", "W", "T", "F", "S")]
    i = 0
    for week in range(4):
        for day in range(7):
            weekend = day in (5, 6)
            bars = []
            for k in range(2 if weekend else 1):
                kind = ("", "b2", "b3")[(week * 7 + day + k) % 3]
                bars.append(ui.div(class_=f"bar {kind}".strip(), style=f"--i:{i}"))
                i += 1
            cells.append(ui.div(*bars, class_="mc we" if weekend else "mc"))
    return ui.div(
        ui.h1("Duty calendars, built fairly"),
        ui.p("RAs mark the nights they can work. The optimizer builds the month, and the GRD reviews, adjusts "
             "and publishes it."),
        ui.tags.ul(ui.tags.li("No back-to-back nights, and at most 3 in a week"),
                   ui.tags.li("Weekday and weekend nights shared evenly, carried month to month"),
                   ui.tags.li("Every rule checked again before a change is published")),
        ui.div(*cells, class_="mini-cal", aria_hidden="true"),
        class_="auth-brand",
    )


def join_staff_ui(link):
    return ui.card(ui.card_body(
        ui.h4(f"Join {link['team']['name']}"),
        ui.p("Pick your own name, then choose the email and password you'll sign in with. Your GRD can see who "
             "claimed each name.", class_="text-muted small"),
        ui.input_select("j_name", "Your name", ["", *link["open_names"]], width="100%",
                        selected=link["open_names"][0] if link["kind"] == "claim" and link["open_names"] else None),
        ui.input_radio_buttons(
            "j_color", "Your color on the calendar",
            {c: ui.span(ui.span(class_="swatch", style=f"--c:{c}"), name) for c, name in link["open_colors"].items()},
            inline=True),
        ui.input_text("j_email", "Email", autocomplete="username", width="100%"),
        ui.input_password("j_pw", "Password (at least 8 characters)", width="100%"),
        ui.input_password("j_pw2", "Password again", width="100%"),
        ui.input_action_button("j_btn", "Join", class_="btn-primary w-100"),
        ui.output_ui("auth_msg"),
    ), class_="auth-card")


def staffs_by_area():
    """{area: {staff id: staff name}}: a staff picker grouped by area."""
    return {area: ACCOUNTS.area_staffs(area) for area in ACCOUNTS.areas()}


def join_grd_ui(link):
    if link["team_ids"]:
        names = ", ".join(STORE.team(t)["name"] for t in link["team_ids"])
        scope = [ui.p(f"You'll run: {names}. This link works once.", class_="text-muted small")]
    else:
        scope = [ui.p("Choose your area, then the staff you're in charge of for duty scheduling. This link works "
                      "once.", class_="text-muted small"),
                 ui.input_select("g_area", "Your area", {"": "Pick your area", **{a: a for a in ACCOUNTS.areas(real_only=True)}},
                                 width="100%"),
                 ui.input_select("g_staff", "Your staff", {"": "Pick your area first"}, width="100%")]
    return ui.card(ui.card_body(
        ui.h4("Create your GRD account"),
        *scope,
        ui.input_text("g_name", "Your name", placeholder="First and last name", autocomplete="name", width="100%"),
        ui.input_text("g_email", "Email", autocomplete="username", width="100%"),
        ui.input_password("g_pw", "Password (at least 8 characters)", width="100%"),
        ui.input_password("g_pw2", "Password again", width="100%"),
        ui.input_action_button("g_btn", "Create account", class_="btn-primary w-100"),
        ui.output_ui("auth_msg"),
    ), class_="auth-card")


def reset_ui():
    return ui.card(ui.card_body(
        ui.h4("Set a new password"),
        ui.input_password("r_pw", "New password (at least 8 characters)", width="100%"),
        ui.input_password("r_pw2", "New password again", width="100%"),
        ui.input_action_button("r_btn", "Save password", class_="btn-primary w-100"),
        ui.output_ui("auth_msg"),
    ), class_="auth-card")


def grd_ui(w):
    teams = [t for t in READY_TEAMS if t["id"] in w.team_ids]
    areas = [a for a in AREA_ORDER if any(t["area"] == a for t in teams)]
    first_area = "East Campus" if "East Campus" in areas else (areas[0] if areas else None)
    # Filled here as well as on area change: after sign-out and back in, the area keeps its value, so the
    # change effect does not fire again.
    first_staffs = {t["id"]: t["name"] for t in teams if t["area"] == first_area}
    build = ui.layout_sidebar(
        ui.sidebar(
            ui.input_select("area", "Area", areas, selected=first_area),
            ui.input_select("staff", "Staff", first_staffs, selected=next(iter(first_staffs), None)),
            ui.input_select("month", "Month", MONTH_CHOICES, selected="2026-11"),
            ui.output_ui("staff_card"),
            ui.h6("Availability submissions", class_="mt-2"),
            ui.output_ui("target_box"),
            ui.output_ui("submissions"),
            ui.input_action_button("grd_enter_btn", "Enter availability for an RA",
                                   class_="btn-sm btn-outline-secondary"),
            width=320,
        ),
        ui.div(
            ui.input_action_button("run", "Run optimization", class_="btn-primary",
                                   data_busy_label="Optimizing…", data_busy_target="#calendar"),
            ui.input_action_button("explain", "Write AI summary", class_="btn-outline-secondary",
                                   data_busy_label="Writing summary…", data_busy_target="#note"),
            ui.input_action_button("publish", "Publish", class_="btn-success"),
            class_="d-flex flex-wrap gap-2 mb-3 action-band",
        ),
        ui.output_ui("status"),
        ui.navset_card_underline(
            ui.nav_panel("Schedule", ui.output_ui("calendar"), ui.output_ui("holds_form"), ui.output_ui("holds_list"),
                         ui.output_ui("edit_box"), ui.output_ui("edit_history"),
                         ui.output_ui("fairness_head"),
                         ui.output_ui("fairness"), ui.output_ui("checks")),
            ui.nav_panel("AI summary", ui.output_ui("note")),
            ui.nav_panel("Availability (all RAs)", ui.output_ui("availability")),
            ui.nav_panel("Fairness so far", ui.output_ui("start_box"), ui.output_ui("start_preview")),
        ),
    )
    setup_choices = {t["id"]: t["name"] for t in STORE.teams() if t["id"] in w.team_ids}
    setup = ui.div(
        ui.input_select("setup_staff", "Staff", setup_choices, width="360px"),
        ui.layout_columns(
            ui.card(ui.card_header("Invite link for your RAs"), ui.output_ui("invite_box")),
            ui.card(
                ui.card_header("Roster"),
                ui.output_ui("roster_box"),
                ui.div(ui.input_text("new_ra", "", placeholder="Add an RA's name"),
                       ui.input_action_button("add_ra_btn", "Add", class_="btn-outline-primary"),
                       class_="d-flex gap-2 align-items-start mt-2"),
                ui.hr(),
                ui.input_select("pick_ra", "Manage an RA", {}, width="100%"),
                ui.div(ui.input_action_button("reset_btn", "Make password reset link", class_="btn-outline-secondary"),
                       ui.input_action_button("replace_btn", "Replace RA", class_="btn-outline-primary"),
                       ui.input_action_button("remove_btn", "Remove from roster", class_="btn-outline-danger"),
                       class_="d-flex flex-wrap gap-2"),
                ui.output_ui("reset_box"),
            ),
            col_widths=(5, 7),
        ),
    )
    panels = [ui.nav_panel("Build schedule", build), ui.nav_panel("Team setup", setup)]
    if w.role == "admin":
        panels.append(ui.nav_panel("Admin", admin_ui()))
    return ui.navset_underline(*panels, id="grd_nav")


def admin_ui():
    return ui.layout_columns(
        ui.card(
            ui.card_header("Invite a GRD"),
            ui.p("Make a link and send it to the GRD yourself (email, text). They open it, choose their area and the "
                 "staff they're in "
                 "charge of, and create their account with an email and password. Each link works once, for 14 days, "
                 "and is shown only when you make it.", class_="small text-muted"),
            ui.input_action_button("admin_invite_btn", "Make GRD invite link", class_="btn-primary"),
            ui.output_ui("admin_new_link"),
            ui.h6("GRD invite links", class_="mt-3"),
            ui.output_ui("admin_invites"),
        ),
        ui.card(
            ui.card_header("GRD accounts"),
            ui.output_ui("admin_grds"),
            ui.hr(),
            ui.input_select("admin_pick_grd", "Manage a GRD", {}, width="100%"),
            ui.div(ui.input_select("admin_staff", "Staff", {"": "Pick a staff", **staffs_by_area()}, width="100%"),
                   class_="mt-1"),
            ui.div(ui.input_action_button("admin_staff_btn", "Change staff", class_="btn-outline-primary"),
                   ui.input_action_button("admin_remove_btn", "Remove GRD", class_="btn-outline-danger"),
                   class_="d-flex gap-2"),
        ),
        ui.card(
            ui.card_header("RA accounts"),
            ui.p("Every RA who has created an account, on every staff. Use this when a staff has no GRD to remove "
                 "an RA's account, for example after removing their GRD.", class_="small text-muted"),
            ui.div(ui.input_select("admin_ra_area", "Area", {"": "All areas", **{a: a for a in ACCOUNTS.areas()}},
                                   width="220px"),
                   ui.input_select("admin_ra_staff", "Staff", {"": "All staffs"}, width="300px"),
                   class_="d-flex flex-wrap gap-3"),
            ui.output_ui("admin_ras"),
            ui.hr(),
            ui.input_select("admin_pick_ra", "Manage an RA account", {}, width="100%"),
            ui.div(ui.input_action_button("admin_ra_replace_btn", "Replace RA", class_="btn-outline-primary"),
                   ui.input_action_button("admin_ra_remove_btn", "Remove from roster", class_="btn-outline-danger"),
                   class_="d-flex gap-2"),
            ui.output_ui("admin_claim_box"),
        ),
        col_widths=(6, 6, 12),
    )


def ra_ui(w):
    t = STORE.team(w.ra_team)
    return ui.layout_sidebar(
        ui.sidebar(
            ui.p(ui.strong(w.ra_name), ui.br(), ui.tags.small(t["name"])),
            ui.input_select("ra_month", "Month", MONTH_CHOICES, selected="2026-12"),
            ui.input_action_button("ra_all_available", "Mark every night Available", class_="btn-outline-secondary"),
            ui.input_action_button("ra_submit", "Submit availability", class_="btn-primary mt-2"),
            width=300,
        ),
        ui.card(ui.card_header("Mark each night"), ui.output_ui("ra_form")),
        ui.card(ui.card_header("Published calendar"), ui.output_ui("ra_published")),
    )


def link_field(field_id, url, note):
    return ui.div(
        ui.div(ui.tags.input(type="text", id=field_id, value=url, readonly=True, class_="form-control form-control-sm"),
               ui.tags.button("Copy", type="button", class_="btn btn-sm btn-outline-primary",
                              onclick=f"copyField('{field_id}')"),
               class_="link-box"),
        ui.p(ui.tags.small(note), class_="text-muted mt-1 mb-0"),
        class_="mt-2",
    )


def server(input, output, session):
    who = reactive.value(None)        # the signed-in Identity, or None
    auth_error = reactive.value(None)  # message shown on the sign-in, join and reset forms
    changed = reactive.value(0)       # bumped whenever data changes
    draft = reactive.value(None)      # latest optimizer run for the selected staff and month
    ai_note = reactive.value(None)    # latest AI summary
    new_invite = reactive.value(None)  # {"team": id, "url": ...}, shown once after making it
    new_reset = reactive.value(None)   # {"team": id, "name": ..., "url": ...}
    pending = reactive.value(None)     # (kind, team_id or user_id, name) waiting for the confirm or replace button
    link_done = reactive.value(False)  # True once someone signed in this visit: the address-bar link is spent
    holds = reactive.value({})         # {(team_id, ym): {"locked": frozenset, "blocked": frozenset}} for the next run
    picked = reactive.value(None)      # (ra, date) whose calendar chip was clicked
    edits = reactive.value({})         # {(team_id, ym): {date: [ras]}} unsaved edits to a published month

    def bump():
        changed.set(changed.get() + 1)

    def fail(msg):
        ui.notification_show(msg, type="error", duration=8)

    async def signed_in(ident):
        auth_error.set(None)
        draft.set(None)
        ai_note.set(None)
        holds.set({})
        edits.set({})
        who.set(ident)
        link_done.set(True)
        await session.send_custom_message("clean_url", {})    # take the token out of the address bar

    def fresh():
        """Re-check the signed-in account before an action that changes data (it may have been removed)."""
        w = who()
        if w is None:
            return None
        f = ACCOUNTS.identity(w.user_id)
        if f is None:
            who.set(None)
            fail("Your account can no longer sign in. Ask your GRD.")
        elif f != w:
            who.set(f)
        return f

    def app_url(**params):
        cd = session.clientdata
        port = cd.url_port()
        host = cd.url_hostname() + (f":{port}" if port and port not in ("80", "443") else "")
        query = "&".join(f"{k}={v}" for k, v in params.items())
        return f"{cd.url_protocol()}//{host}{cd.url_pathname()}?{query}"

    @reactive.calc
    def link():
        """The invite or reset link in the address bar, if any: (kind, token, details or None)."""
        if link_done():
            return None
        q = parse_qs((session.clientdata.url_search() or "").lstrip("?"))
        for kind in ("join", "reset"):
            if q.get(kind):
                token = q[kind][0]
                return kind, token, ACCOUNTS.read_link(token)
        return None

    # ---------------- header and page ----------------
    @render.ui
    def whoami():
        w = who()
        if w is None:
            return None
        name = (w.ra_name if w.role == "ra" else w.name) or w.email
        role = {"admin": "Admin", "grd": "GRD", "ra": "RA"}[w.role]
        return ui.span(ui.span(name, class_="who-name"), ui.span(role, class_="who-role"),
                       ui.input_action_link("sign_out", "Sign out"), class_="who")

    @render.ui
    def page():
        w = who()
        if w is not None:
            return grd_ui(w) if w.is_grd else ra_ui(w)
        lk = link()
        if lk is None:
            return auth_page(signin_ui())
        kind, _, details = lk
        if details is None:
            return auth_page(signin_ui(ui.div("This link has expired, was turned off, or was already used. Ask your GRD "
                                              "for a new one, or sign in below.", class_="alert alert-warning py-2")))
        if kind == "reset" and details["kind"] == "reset":
            return auth_page(reset_ui())
        if kind == "join" and details["kind"] in ("staff", "claim"):
            return auth_page(join_staff_ui(details))
        if kind == "join" and details["kind"] == "grd":
            return auth_page(join_grd_ui(details))
        return auth_page(signin_ui())

    @render.ui
    def auth_msg():
        m = auth_error()
        return ui.div(m, class_="alert alert-danger py-2 mt-3 mb-0") if m else None

    async def attempt(fn):
        try:
            ident = fn()
        except AuthError as e:
            auth_error.set(str(e))
            return
        except Exception:
            auth_error.set("Something went wrong on our side. Try again in a minute.")
            return
        await signed_in(ident)

    @reactive.effect
    @reactive.event(input.si_btn)
    async def _sign_in():
        conn = session.http_conn
        # Every X-Forwarded-For line, in order: a proxy may add its own line after one the visitor wrote.
        forwarded = ", ".join(conn.headers.getlist("x-forwarded-for")) or None
        visitor = visitor_address(forwarded, conn.client.host if conn.client else None)

        def sign_in():
            try:
                return ACCOUNTS.sign_in(input.si_email(), input.si_pw(), visitor=visitor)
            except AuthError as e:          # the Connect Cloud log: who was refused and why, never the email
                hops = len(forwarded.split(",")) if forwarded else 0
                try:                                                # TEMPORARY, see forwarding_check
                    check = forwarding_check(conn.headers)
                except Exception:
                    check = "forwarding check failed"
                log_refused_sign_in("Sign-in refused for %s (X-Forwarded-For entries: %d): %s. Forwarding check: %s",
                                    visitor or "an unknown address", hops, e, check)
                raise

        await attempt(sign_in)

    @reactive.effect
    @reactive.event(input.j_btn)
    async def _join_staff():
        lk = link()
        req(lk)
        if not input.j_name():
            auth_error.set("Pick your name.")
            return
        await attempt(lambda: ACCOUNTS.join_staff(lk[1], input.j_name(), input.j_email(), input.j_pw(),
                                                  input.j_pw2(), color=input.j_color() or None))

    @reactive.effect
    @reactive.event(input.g_btn)
    async def _join_grd():
        lk = link()
        req(lk)
        staff = input.g_staff() if not lk[2]["team_ids"] else None
        await attempt(lambda: ACCOUNTS.join_grd(lk[1], input.g_email(), input.g_pw(), input.g_pw2(), staff=staff,
                                                name=input.g_name()))

    @reactive.effect
    @reactive.event(input.g_area)
    def _join_staff_choices():
        area = input.g_area()
        staffs = ACCOUNTS.area_staffs(area) if area else {}
        ui.update_select("g_staff", choices={"": "Pick your staff" if staffs else "Pick your area first", **staffs})

    @reactive.effect
    @reactive.event(input.r_btn)
    async def _reset():
        lk = link()
        req(lk)
        await attempt(lambda: ACCOUNTS.reset_password(lk[1], input.r_pw(), input.r_pw2()))

    if LOCAL_MODE:
        @reactive.effect
        @reactive.event(input.local_grd)
        async def _local_grd():
            await signed_in(ACCOUNTS.identity(LOCAL_USERS["grd"]))

        @reactive.effect
        @reactive.event(input.local_admin)
        async def _local_admin():
            await signed_in(ACCOUNTS.identity(LOCAL_USERS["admin"]))

        @reactive.effect
        @reactive.event(input.local_ra)
        async def _local_ra():
            await signed_in(ACCOUNTS.identity(LOCAL_USERS["ra"]))

    @reactive.effect
    @reactive.event(input.sign_out)
    async def _sign_out():
        who.set(None)
        draft.set(None)
        ai_note.set(None)
        new_invite.set(None)
        new_reset.set(None)
        await session.send_custom_message("clean_url", {})

    # ---------------- GRD: build schedule ----------------
    def grd():
        w = who()
        req(w is not None and w.is_grd)
        return w

    @reactive.effect
    @reactive.event(input.area)
    def _staff_choices():
        w = grd()
        teams = {t["id"]: t["name"] for t in READY_TEAMS if t["area"] == input.area() and t["id"] in w.team_ids}
        ui.update_select("staff", choices=teams, selected=next(iter(teams), None))

    @reactive.calc
    def team():
        w = grd()
        req(input.staff() in w.team_ids)       # the server decides, whatever the page sends
        return STORE.team(input.staff())

    @reactive.calc
    def key():
        return team()["id"], input.month()

    @reactive.calc
    def shown():
        changed()
        d = draft()
        if d and d["key"] == key():
            return {**d, "status": "draft"}
        pub = STORE.published(team(), input.month())
        if not pub:
            return None
        pending = edits().get(key())
        if pending:
            try:
                return {**STORE.preview_edit(team(), input.month(), pending), "status": "published", "editing": True}
            except ValueError:          # the roster or calendar changed under the edits: drop them
                edits.set({k: v for k, v in edits().items() if k != key()})
        return {**pub, "status": "published"}

    @render.ui
    def staff_card():
        w = grd()
        not_ready = [ui.tags.small(f"Not ready: {t['name']} (missing {' and '.join(missing_setup(t))})",
                                   class_="d-block text-muted mt-1")
                     for t in STORE.teams() if t["area"] == input.area() and missing_setup(t) and t["id"] in w.team_ids]
        if not input.staff():
            return ui.div(ui.p("No staff to show for this area.", class_="text-muted"), *not_ready)
        t = team()
        size = (f"{t['staff_size']} RAs" if t["staff_size"]
                else f"Staff size not entered yet (demo uses {DEMO_STAFF_SIZE} made-up RAs)")
        return ui.div(
            ui.tags.small(
                ui.strong(t["name"]), ui.br(),
                f"Buildings: {', '.join(t['buildings'])}", ui.br(),
                f"{size}, {t['weekday_coverage']} on duty weekday nights, "
                f"{t['weekend_coverage']} on weekend nights",
                *([ui.br(), ui.em(t["note"])] if t.get("note") else []),
            ),
            *not_ready,
            class_="p-2 bg-light rounded",
        )

    @render.ui
    def target_box():
        t, ym = team(), input.month()       # re-drawn only when the staff or month changes, so typing isn't reset
        target = STORE.target_date(t, ym)
        return ui.div(
            ui.input_date("target", "Target date" if target else "Set a target date", value=target, width="150px"),
            ui.input_action_button("target_btn", "Save", class_="btn-sm btn-outline-primary"),
            class_="d-flex gap-2 align-items-end target-row",
        )

    @reactive.effect
    @reactive.event(input.target_btn)
    def _save_target():
        if not grd_may_act():
            return
        try:
            STORE.set_target_date(team(), input.month(), input.target())
        except Exception as e:
            fail(f"Saving the target date failed: {e}")
            return
        bump()
        d = input.target()
        ui.notification_show(f"Target date for {month_label(input.month())}: {d:%a %b %d}" if d
                             else "Target date cleared.", type="message")

    @render.ui
    def submissions():
        changed()
        reactive.invalidate_later(REFRESH_SECONDS)
        st = STORE.submission_status(team(), input.month())
        target = st["target"]
        head = f"{st['done']} of {st['total']} submitted" + (f", due {target:%a %b %d}" if target
                                                             else ", no target date set")
        colors = team_colors(team(), [x["ra"] for x in st["rows"]])      # the same colours as on the calendar
        items = []
        for x in st["rows"]:
            if x["submitted"]:
                tag = ("demo data" if x["source"] == "demo" else
                       f"entered by GRD {x['when']}" if x["source"] == "grd" else f"submitted {x['when']}")
                state = ui.span(tag, ui.span(" late", class_="text-warning-emphasis fw-semibold") if x["late"] else None,
                                class_="state")
            else:
                state = ui.span("overdue" if x["overdue"] else "not yet",
                                class_="state text-danger fw-semibold" if x["overdue"] else "state")
            items.append(ui.tags.li(ui.span(ui.HTML(tick(colors[x["ra"]])), x["ra"], class_="name"), state))
        short = st["not_on_roster"]
        if short:
            items.append(ui.tags.li(
                ui.span(f"{short} RA{'s' if short > 1 else ''} not on the roster yet", class_="name text-muted"),
                ui.span("add in Team setup", class_="state text-danger fw-semibold")))
        return ui.div(ui.div(head, class_="sub-head"), ui.tags.ul(*items, class_="sub-list"))

    # GRD enters availability for an RA (for example one who sent it by text or can't sign in)
    @reactive.effect
    @reactive.event(input.grd_enter_btn)
    def _grd_enter():
        if not grd_may_act():
            return
        t, ym = team(), input.month()
        missing = STORE.missing_submissions(t, ym)
        roster = STORE.roster(t)
        ui.modal_show(ui.modal(
            ui.input_select("grd_ra", "RA", roster, selected=missing[0] if missing else roster[0] if roster else None),
            ui.output_ui("grd_form"),
            title=f"Enter availability, {month_label(ym)}",
            footer=ui.div(
                ui.input_action_button("grd_all_available", "Mark every night Available",
                                       class_="btn-outline-secondary"),
                ui.input_action_button("grd_save", "Save for this RA", class_="btn-primary"),
                ui.modal_button("Cancel"),
                class_="d-flex gap-2",
            ),
            size="xl",
            easy_close=False,
        ))

    @render.ui
    def grd_form():
        t, ym = team(), input.month()
        ra = input.grd_ra()
        req(ra in STORE.roster(t))
        dates, cov = STORE.month_frame(t, ym)
        marks = STORE.marks_for(t, ym)
        when = STORE.submissions(t, ym).get(ra)
        return ui.div(
            ui.p(ui.tags.small(f"Saved as entered by the GRD. {ra}'s last submission: {when or 'none yet'}."),
                 class_="text-muted"),
            mark_grid(dates, cov, {d: marks.get((ra, d), AVAILABLE) for d in dates}, "ga"),
        )

    @reactive.effect
    @reactive.event(input.grd_all_available)
    def _grd_all_available():
        dates, cov = STORE.month_frame(team(), input.month())
        for d in dates:
            if cov[d] > 0:
                ui.update_select(field_id(d, "ga"), selected=AVAILABLE)

    @reactive.effect
    @reactive.event(input.grd_save)
    def _grd_save():
        if not grd_may_act():
            return
        t, ym = team(), input.month()
        ra = input.grd_ra()
        dates, cov = STORE.month_frame(t, ym)
        try:
            STORE.submit(t, ym, ra, {d: input[field_id(d, "ga")]() for d in dates if cov[d] > 0}, source="grd")
        except Exception as e:      # not on the roster, bad marks, or the database failed: nothing was saved
            fail(f"Saving failed, nothing was saved: {e}")
            return
        ui.modal_remove()
        bump()
        ui.notification_show(f"Saved {ra}'s availability for {month_label(ym)}.", type="message")

    def grd_may_act():
        f = fresh()
        return f is not None and f.is_grd and input.staff() in f.team_ids

    @reactive.effect
    @reactive.event(input.run)
    def _run():
        if not grd_may_act():
            return
        t, ym = team(), input.month()
        blockers = STORE.run_blockers(t, ym)
        if blockers:
            ui.notification_show(ui.div(ui.strong("Not ready to optimize yet:"),
                                        ui.tags.ul(*[ui.tags.li(b) for b in blockers])),
                                 type="warning", duration=10)
            return
        h = cur_holds()
        try:
            d = STORE.run(t, ym, h["locked"], h["blocked"])
        except LockConflict as e:
            ui.notification_show(ui.div(ui.strong("These locks can't all hold, so nothing was run:"),
                                        ui.tags.ul(*[ui.tags.li(p) for p in e.problems])),
                                 type="error", duration=15)
            return
        draft.set(d)
        ai_note.set(None)

    @reactive.effect
    @reactive.event(input.publish)
    def _publish():
        if not grd_may_act():
            return
        d = draft()
        if not d or d["key"] != key():
            ui.notification_show("Run the optimizer for this staff and month first.", type="warning")
            return
        if holds_pending():
            ui.notification_show("Your lock and block changes aren't in this draft yet. Run optimization first.",
                                 type="warning")
            return
        try:
            STORE.publish(d)
        except Exception as e:      # database unreachable or a save failed: nothing was published
            fail(f"Publishing failed, nothing was saved: {e}")
            return
        draft.set(None)
        bump()
        ui.notification_show(f"Published {month_label(input.month())}. Next month will carry these balances forward.",
                             type="message")

    @reactive.effect
    @reactive.event(input.explain)
    def _explain():
        s = shown()
        if not s:
            ui.notification_show("Run the optimizer first.", type="warning")
            return
        facts = build_facts(s["inp"], s["result"], s["ledger"], team=team()["name"], month=month_label(input.month()))
        try:
            out = write_note(facts)
            ai_note.set({"key": key(), **out})
        except Exception as e:      # missing key, network, rate limit
            ai_note.set({"key": key(), "error": str(e)})

    @render.ui
    def status():
        s = shown()
        if not s:
            return ui.p(ui.span("No schedule yet", class_="status-pill none"))
        pill = ui.span("Draft, not published" if s["status"] == "draft" else f"Published {s.get('published_at', '')}",
                       class_=f"status-pill {s['status']}")
        carried = s.get("carried_from")
        carry = ("starting from the counts the GRD entered" if carried == START
                 else f"fairness carried forward from {month_label(carried)}" if carried
                 else "no carry-forward, since the previous month isn't published")
        unc = sum(s["result"]["uncovered"].values())
        cover = "every night covered" if not unc else f"{unc} RA-nights uncovered"
        stale = (ui.span(" Locks changed: press Run optimization to apply them.", class_="text-danger fw-semibold")
                 if s["status"] == "draft" and holds_pending() else None)
        n_edits = len(s["result"].get("edits", []))
        edited = f", edited {n_edits} time{'s' if n_edits != 1 else ''}" if n_edits else ""
        unsaved = (ui.span(f" Unsaved changes on {len(s['changed'])} night{'s' if len(s['changed']) != 1 else ''}.",
                           class_="text-danger fw-semibold") if s.get("editing") else None)
        delete = (ui.tags.button("Delete published calendar", type="button",
                                 class_="btn btn-sm btn-link text-danger p-0 ms-2 align-baseline",
                                 onclick="Shiny.setInputValue('unpublish_ask', Date.now(), {priority: 'event'})")
                  if s["status"] == "published" else None)
        return ui.p(pill, f" {month_label(input.month())}: {cover}, {carry}{edited}.", stale, unsaved, delete)

    @reactive.effect
    @reactive.event(input.unpublish_ask)
    def _ask_unpublish():
        if not grd_may_act():
            return
        t, ym = team(), input.month()
        if STORE.published(t, ym) is None:
            return
        m = month_label(ym)
        ui.modal_show(ui.modal(
            ui.div(ui.strong(f"This deletes the published {m} calendar for {t['name']}. It can't be undone."),
                   class_="alert alert-danger py-2"),
            ui.tags.ul(
                ui.tags.li(f"Your RAs will no longer see {m}'s calendar, and its edit history is deleted."),
                ui.tags.li(f"The fairness balances from {m} are deleted, so the next month can't carry forward "
                           f"from {m} until you publish it again."),
                ui.tags.li("Availability your RAs submitted stays, so you can run the optimizer and publish again."),
            ),
            ui.input_text("unpublish_text", "Type DELETE to confirm", width="100%"),
            title=f"Delete the published {m} calendar?", easy_close=True, footer=ui.div(
                ui.modal_button("Cancel"),
                ui.input_action_button("unpublish_btn", f"Delete {m} calendar", class_="btn-danger"),
                class_="d-flex gap-2")))

    @reactive.effect
    @reactive.event(input.unpublish_btn)
    def _unpublish():
        if not grd_may_act():
            return
        if (input.unpublish_text() or "").strip().upper() != "DELETE":
            fail("Type DELETE in the box to confirm.")
            return
        t, ym = team(), input.month()
        try:
            STORE.unpublish(t, ym)
        except ValueError as e:
            fail(str(e))
            return
        except Exception:
            fail("That didn't work, nothing was deleted. Try again in a minute.")
            return
        ui.modal_remove()
        draft.set(None)
        ai_note.set(None)
        edits.set({k: v for k, v in edits().items() if k != key()})
        bump()
        ui.notification_show(f"Deleted the published {month_label(ym)} calendar. Run optimization to build it again.",
                             type="message")

    @render.ui
    def calendar():
        s = shown()
        if not s:
            return ui.div(ui.p(f"No draft for {month_label(input.month())} yet.", class_="fw-semibold mb-1"),
                          ui.p("Press Run optimization to build one from the availability your RAs submitted. "
                               "You can lock or block names and run it again as often as you like.",
                               class_="text-muted mb-0"), class_="empty-cal")
        colors = team_colors(team(), s["inp"].ras)
        if s["status"] != "draft":
            return ui.HTML(calendar_html(s["inp"], s["result"]["assignments"], s["result"]["uncovered"],
                                         pickable=True, changed=s.get("changed", ()), colors=colors))
        h = cur_holds()
        return ui.HTML(calendar_html(s["inp"], s["result"]["assignments"], s["result"]["uncovered"],
                                     locked=h["locked"], blocked=h["blocked"], editable=True, colors=colors))

    # ---------------- GRD: lock and block, then re-run ----------------
    NO_HOLDS = {"locked": frozenset(), "blocked": frozenset()}

    @reactive.calc
    def cur_holds():
        return holds().get(key(), NO_HOLDS)

    def holds_pending():
        """True when the locks and blocks for the next run differ from the ones the current draft used."""
        d, h = draft(), cur_holds()
        return bool(d and d["key"] == key() and (d["inp"].locked != h["locked"] or d["inp"].blocked != h["blocked"]))

    def open_nights():
        dates, cov = STORE.month_frame(team(), input.month())
        return [d for d in dates if cov[d] > 0]

    def set_hold(ra, d, action):
        """action: lock, block or clear. Checked here on the server, whatever the page sent."""
        if not grd_may_act() or ra not in STORE.roster(team()) or d not in open_nights():
            return
        h = cur_holds()
        locked, blocked = set(h["locked"]) - {(ra, d)}, set(h["blocked"]) - {(ra, d)}
        if action == "lock":
            locked.add((ra, d))
        elif action == "block":
            blocked.add((ra, d))
        holds.set({**holds(), key(): {"locked": frozenset(locked), "blocked": frozenset(blocked)}})

    @reactive.effect
    @reactive.event(input.chip_pick)
    def _chip_pick():
        v = input.chip_pick()
        try:
            ra, d = str(v["ra"]), date.fromisoformat(str(v["date"]))
        except (KeyError, TypeError, ValueError):
            return
        if not grd_may_act() or ra not in STORE.roster(team()) or d not in open_nights():
            return
        picked.set((ra, d))
        h = cur_holds()
        now = ("locked on duty" if (ra, d) in h["locked"] else "blocked from this night" if (ra, d) in h["blocked"]
               else "on duty in this draft")
        ui.modal_show(ui.modal(
            ui.p(f"{ra} is {now}. Locks and blocks take effect when you run the optimizer again; "
                 "everything else is re-optimized around them."),
            title=f"{ra}, {d:%a %b %d}",
            footer=ui.div(
                ui.input_action_button("pick_lock", "Lock on duty", class_="btn-primary"),
                ui.input_action_button("pick_block", "Block this night", class_="btn-outline-danger"),
                ui.input_action_button("pick_clear", "Clear", class_="btn-outline-secondary")
                if now != "on duty in this draft" else None,
                ui.modal_button("Cancel"),
                class_="d-flex gap-2",
            ),
            easy_close=True,
        ))

    def _picked_action(action):
        p = picked()
        ui.modal_remove()
        if p:
            set_hold(*p, action)
            picked.set(None)

    @reactive.effect
    @reactive.event(input.pick_lock)
    def _pick_lock():
        _picked_action("lock")

    @reactive.effect
    @reactive.event(input.pick_block)
    def _pick_block():
        _picked_action("block")

    @reactive.effect
    @reactive.event(input.pick_clear)
    def _pick_clear():
        _picked_action("clear")

    @render.ui
    def holds_form():
        req(shown())
        t = team()
        nights = {d.isoformat(): f"{d:%a %b %d}" for d in open_nights()}
        return ui.div(
            ui.h6("Lock or block", class_="mt-3"),
            ui.div(
                ui.input_select("hold_ra", "RA", STORE.roster(t), width="180px"),
                ui.input_select("hold_night", "Night", nights, width="180px"),
                ui.input_action_button("hold_lock_btn", "Lock on duty", class_="btn-outline-primary"),
                ui.input_action_button("hold_block_btn", "Block", class_="btn-outline-danger"),
                class_="d-flex flex-wrap gap-2 align-items-end",
            ),
        )

    @render.ui
    def holds_list():
        req(shown())
        h = cur_holds()
        if not h["locked"] and not h["blocked"]:
            return ui.p(ui.tags.small("No locks or blocks. Click a name on the draft calendar, or use the form above."),
                        class_="text-muted")

        def fmt(pairs):
            return "; ".join(f"{r} {d:%a %b %d}" for r, d in sorted(pairs, key=lambda p: (p[1], p[0]))) or "none"
        return ui.div(
            ui.tags.small(ui.strong("Locked: "), fmt(h["locked"]), ui.br(), ui.strong("Blocked: "), fmt(h["blocked"])),
            ui.input_action_button("hold_clear_all", "Clear all locks and blocks", class_="btn-sm btn-link px-0"),
            class_="mt-2",
        )

    def _form_hold(action):
        try:
            d = date.fromisoformat(input.hold_night())
        except (TypeError, ValueError):
            return
        set_hold(input.hold_ra(), d, action)

    @reactive.effect
    @reactive.event(input.hold_lock_btn)
    def _hold_lock():
        _form_hold("lock")

    @reactive.effect
    @reactive.event(input.hold_block_btn)
    def _hold_block():
        _form_hold("block")

    @reactive.effect
    @reactive.event(input.hold_clear_all)
    def _hold_clear_all():
        if grd_may_act():
            holds.set({k: v for k, v in holds().items() if k != key()})

    # ---------------- GRD: edit the published calendar ----------------
    def published_shown():
        s = shown()
        req(s and s["status"] == "published")
        return s

    @render.ui
    def edit_box():
        s = published_shown()
        nights = {d.isoformat(): f"{d:%a %b %d}" for d in s["inp"].dates if s["inp"].coverage[d] > 0}
        with reactive.isolate():       # keep what the GRD picked and typed when this re-draws after Apply
            current, note = isolated("edit_night"), isolated("edit_note") or ""
        current = current if current in nights else next(iter(nights))
        choices, on = night_choices(s, date.fromisoformat(current))
        parts = [
            ui.h6("Edit the published calendar", class_="mt-3"),
            ui.p(ui.tags.small("For swaps and fill-ins after publishing. Click a night on the calendar (or pick it "
                               "here), choose who is on duty, and press Apply. Changes are checked against the rules "
                               "and saved only when you press Save changes. A rule may break; you'll see a warning."),
                 class_="text-muted"),
            ui.div(
                ui.input_select("edit_night", "Night", nights, selected=current, width="170px"),
                ui.input_selectize("edit_ras", "On duty", choices, selected=on, multiple=True, width="320px"),
                ui.input_action_button("edit_apply", "Apply", class_="btn-outline-primary"),
                class_="d-flex flex-wrap gap-2 align-items-end",
            ),
        ]
        if s.get("editing"):
            before = STORE.published(team(), input.month())["result"]["assignments"]
            lines = [ui.tags.li(f"{d:%a %b %d}: {', '.join(before.get(d, [])) or 'nobody'} → "
                                f"{', '.join(s['result']['assignments'][d]) or 'nobody'}") for d in s["changed"]]
            warn = (ui.div(ui.strong("These changes break a rule (you can still save):"),
                           ui.tags.ul(*[ui.tags.li(p) for p in s["new_problems"]], class_="mb-0"),
                           class_="alert alert-warning py-2 mt-2")
                    if s["new_problems"] else ui.p("Rule check on the changes: all rules still pass.",
                                                   class_="text-success mt-2 mb-1"))
            parts += [
                ui.div(ui.strong("Unsaved changes"), ui.tags.ul(*lines, class_="small mb-0"), class_="mt-2")
                if lines else ui.p("Your changes put every night back the way it was.", class_="text-muted mt-2"),
                warn,
                ui.input_text("edit_note", "Note for the edit history (optional)", value=note,
                              placeholder="e.g. Ana and Brooke swapped", width="420px"),
                ui.div(ui.input_action_button("edit_save", "Save changes", class_="btn-success"),
                       ui.input_action_button("edit_discard", "Discard", class_="btn-outline-secondary"),
                       class_="d-flex gap-2"),
            ]
        return ui.div(*parts, class_="edit-box")

    def isolated(name):
        try:
            return input[name]()
        except Exception:               # not on the page yet
            return None

    def night_choices(s, d):
        """Every RA on the month's roster, labelled with their mark for night d, and who's on duty (with edits)."""
        inp = s["inp"]
        choices = {r: f"{r} ({MARK_CHOICES.get(inp.availability.get((r, d)), 'no mark')})" for r in inp.ras}
        return choices, s["result"]["assignments"].get(d, [])

    @reactive.effect
    @reactive.event(input.edit_night)
    def _edit_choices():
        s = published_shown()
        try:
            d = date.fromisoformat(input.edit_night())
        except (TypeError, ValueError):
            return
        choices, on = night_choices(s, d)
        ui.update_selectize("edit_ras", choices=choices, selected=on)

    @reactive.effect
    @reactive.event(input.day_pick)
    def _day_pick():
        published_shown()
        ui.update_select("edit_night", selected=input.day_pick())

    @reactive.effect
    @reactive.event(input.edit_apply)
    def _edit_apply():
        if not grd_may_act():
            return
        s = published_shown()
        try:
            d = date.fromisoformat(input.edit_night())
        except (TypeError, ValueError):
            return
        ras = [r for r in s["inp"].ras if r in (input.edit_ras() or ())]       # keep roster order
        pending = {**edits().get(key(), {}), d: ras}
        try:
            STORE.preview_edit(team(), input.month(), pending)
        except ValueError as e:
            fail(str(e))
            return
        edits.set({**edits(), key(): pending})

    @reactive.effect
    @reactive.event(input.edit_discard)
    def _edit_discard():
        edits.set({k: v for k, v in edits().items() if k != key()})

    @reactive.effect
    @reactive.event(input.edit_save)
    def _edit_save():
        f = fresh()
        if f is None or not f.is_grd or input.staff() not in f.team_ids:
            return
        pending = edits().get(key())
        if not pending:
            return
        try:
            entry = STORE.edit_published(team(), input.month(), pending, by=f.email, note=input.edit_note() or "")
        except ValueError as e:
            fail(f"Nothing was saved: {e}")
            return
        except Exception as e:      # database failed: the edit is saved all at once or not at all
            fail(f"Saving failed, nothing was saved: {e}")
            return
        edits.set({k: v for k, v in edits().items() if k != key()})
        bump()
        later = entry["recalculated"]
        msg = f"Saved {len(entry['changes'])} change{'s' if len(entry['changes']) != 1 else ''}. Balances recalculated"
        msg += f" for {month_label(input.month())}" + (f" and {', '.join(month_label(m) for m in later)}." if later
                                                        else ".")
        ui.notification_show(msg, type="warning" if entry["problems"] else "message", duration=8)

    @render.ui
    def edit_history():
        s = published_shown()
        log = s["result"].get("edits", [])
        if not log:
            return None
        items = []
        for e in reversed(log):
            at = fmt_time(datetime.fromisoformat(e["at"]))
            ch = "; ".join(f"{date.fromisoformat(c['night']):%b %d}: {', '.join(c['from']) or 'nobody'} → "
                           f"{', '.join(c['to']) or 'nobody'}" for c in e["changes"])
            items.append(ui.tags.li(
                ui.strong(at), f" by {e['by']}: {ch}", f'. "{e["note"]}"' if e.get("note") else "",
                ui.span(f" Broke a rule: {'; '.join(e['problems'])}", class_="text-warning-emphasis")
                if e.get("problems") else None,
            ))
        return ui.div(ui.h6("Edit history", class_="mt-3"), ui.tags.ul(*items, class_="small"))

    @render.ui
    def fairness_head():
        return ui.h6("Fairness by RA", class_="mt-3") if shown() else None

    @render.ui
    def fairness():
        s = shown()
        req(s)
        changed()                                   # re-read the semester when any month is published or edited
        team_id, ym = s["key"]
        semester, year = semester_of(ym)[0], academic_year(ym)[0]
        before = STORE.nights_to_date(STORE.team(team_id), ym)
        spring = int(ym[5:]) <= 5                  # in the fall the year so far is the semester so far
        colors = team_colors(team(), s["inp"].ras)

        def num(v, first=False):
            return ui.tags.td(v, class_="num gs" if first else "num")

        rows = []
        for r in s["inp"].ras:
            row = s["ledger"][r]
            month = row["count"]
            so_far = {k: {c: before[k].get(r, {}).get(c, 0) + month[c] for c in ("weekday", "weekend")}
                      for k in ("semester", "year")}
            rows.append(ui.tags.tr(
                ui.tags.td(ui.HTML(tick(colors[r])), r, class_="ra"),
                num(month["weekday"], True), num(month["weekend"]),
                num(so_far["semester"]["weekday"], True), num(so_far["semester"]["weekend"]),
                *((num(so_far["year"]["weekday"], True), num(so_far["year"]["weekend"])) if spring else ()),
                # a true minus sign, so signed figures line up
                num(f"{row['balance']['weekday']:+.2f}".replace("-", "−"), True),
                num(f"{row['balance']['weekend']:+.2f}".replace("-", "−")),
                num(f"{row['preferred']} of {row['assigned']}", True),
                ui.tags.td("; ".join(row["flags"]), class_="why"),
            ))
        pair = (ui.tags.th("Weekday", class_="num gs"), ui.tags.th("Weekend", class_="num"))
        head = [
            ui.tags.tr(ui.tags.th("RA", rowspan="2"),
                       ui.tags.th(month_label(ym), colspan="2", class_="num gs"),
                       ui.tags.th(f"{semester} to date", colspan="2", class_="num gs"),
                       ui.tags.th(f"{year} to date", colspan="2", class_="num gs") if spring else None,
                       ui.tags.th("Catch-up balance", colspan="2", class_="num gs"),
                       ui.tags.th("Preferred granted", rowspan="2", class_="num gs"),
                       ui.tags.th("Flags", rowspan="2"), class_="grp"),
            ui.tags.tr(*pair, *pair, *pair, *(pair if spring else ())),
        ]
        return ui.div(ui.tags.table(ui.tags.thead(*head), ui.tags.tbody(*rows), class_="table roster fair"),
                      class_="table-responsive")

    @render.ui
    def checks():
        s = shown()
        req(s)
        share = {c: s["inp"].share(c) for c in ("weekday", "weekend")}
        problems = check_rules(s["inp"], s["result"]["assignments"])
        parts = [ui.p(ui.tags.small(
            f"Even share this month: {share['weekday']:.2f} weekday and {share['weekend']:.2f} weekend nights per RA. "
            "To-date totals add this month to the published months before it and any starting point you entered "
            "(Fall runs August to December, Spring January to May, the year August to May). Catch-up balance = "
            "nights counted for fairness minus fair share, summed across months: +1.00 means one night more than "
            "even, so that RA gets fewer next."), class_="text-muted mt-2")]
        parts.append(ui.p("Rule check: all rules pass." if not problems
                          else "Rule check problems: " + "; ".join(problems)))
        for issue in s["result"]["diagnosis"]:
            blocked = "; ".join(f"{r}: {', '.join(w)}" for r, w in issue.get("blocked_by", {}).items())
            parts.append(ui.div(
                ui.strong(f"{issue['date']:%a %b %d}: {issue['type']}"), f" - {issue['reason']}.",
                ui.br() if blocked else None, ui.tags.small(blocked) if blocked else None,
                class_="alert alert-danger py-2",
            ))
        return ui.div(*parts)

    @render.ui
    def note():
        n = ai_note()
        if not n or n["key"] != key():
            return ui.p("Press 'Write AI summary' after running the optimizer. The LLM explains the draft; "
                        "it never assigns nights. Code checks every name and number before the note is shown.",
                        class_="text-muted")
        if n.get("error"):
            return ui.div(f"Groq call failed: {n['error']}", class_="alert alert-warning")
        if n["note"]:
            return ui.div(ui.markdown(n["note"]),
                          ui.p(ui.tags.small(f"Model: {n['model']}. Check against the solver's facts: passed"
                                             f"{' after a retry' if len(n['attempts']) > 1 else ''}."),
                               class_="text-muted"))
        return ui.div("The summary failed the fact check, so it isn't shown: " + "; ".join(n["problems"]),
                      class_="alert alert-warning")

    @render.ui
    def availability():
        changed()
        inp, _ = STORE.month_input(team(), input.month())
        return ui.HTML(availability_html(inp))

    # ---------------- GRD: fairness starting point ----------------
    def sc_id(kind, ra):
        return f"sc_{kind}_{ra.encode().hex()}"        # input ids from the name, so they can't drift from the roster

    def start_groups(ym):
        """What the GRD enters for a month, in order, as (key, label): for a spring month, the fall ("earlier"); and,
        except in January and August, the nights earlier in this semester ("this")."""
        spring = int(ym[5:]) <= 5
        groups = [("earlier", semester_of(academic_year(ym)[1][0])[0])] if spring else []
        if not ym.endswith(("-01", "-08")):
            groups.append(("this", f"{semester_of(ym)[0]} before {month_label(ym).split()[0]}"))
        return groups

    @render.ui
    def start_box():
        changed()
        t, ym = team(), input.month()
        roster = STORE.roster(t)
        to_date = STORE.nights_to_date(t, ym)
        groups = start_groups(ym)

        def prefill(g, r, c):
            sem = to_date["semester"].get(r, {}).get(c, 0)
            return to_date["year"].get(r, {}).get(c, 0) - sem if g == "earlier" else sem

        saved = STORE.start_counts(t, ym)
        has = bool(saved)
        prev = prev_ym(ym)
        prev_pub = prev >= MONTHS[0] and STORE.published(t, prev) is not None
        if has:
            src = (f"{month_label(ym)} starts from the nights you entered below. It replaces carry-forward"
                   + (f" from {month_label(prev)}." if prev_pub else "."))
        elif prev_pub:
            src = (f"{month_label(ym)} carries forward from {month_label(prev)}. The numbers below are the running "
                   "totals so far; change any and save to correct them.")
        else:
            src = (f"{month_label(prev)} isn't published, so everyone starts {month_label(ym)} even. If your staff "
                   f"was on duty before {month_label(ym)} (for example you start using the app in January), enter "
                   "the nights each RA has worked so far this year"
                   + (", last semester's and this semester's apart." if len(groups) > 1 else "."))
        colors = team_colors(t, roster)
        rows = [ui.tags.tr(
            ui.tags.td(ui.HTML(tick(colors[r])), r, class_="ra"),
            *(ui.tags.td(ui.input_numeric(sc_id(f"{g}_{c}", r), None, prefill(g, r, c), min=0, max=500, step=1,
                                          width="90px"), class_="gs" if c == "weekday" else None)
              for g, _ in groups for c in ("weekday", "weekend")),
        ) for r in roster]
        head = [ui.tags.tr(ui.tags.th("RA", rowspan="2"),
                           *(ui.tags.th(label, colspan="2", class_="gs") for _, label in groups), class_="grp"),
                ui.tags.tr(*(ui.tags.th(c, class_="gs" if c == "Weekday" else None)
                             for _ in groups for c in ("Weekday", "Weekend")))]
        published_note = (ui.div(f"{month_label(ym)} is already published. A change here is used the next time you "
                                 f"run it; publish it again to update it.", class_="alert alert-warning py-2")
                          if STORE.published(t, ym) else None)
        return ui.div(
            ui.p(src),
            ui.p(ui.tags.small("Weekend nights are Friday and Saturday nights (plus any the hall calendar adds). Each "
                               "RA starts the month at their nights minus the staff average, so an RA with more "
                               "nights than average gets fewer this month. For an RA new to the staff, enter about "
                               "the staff average so they start even instead of getting extra nights to catch up."),
                 class_="text-muted"),
            published_note,
            ui.tags.table(ui.tags.thead(*head), ui.tags.tbody(*rows),
                          class_="table table-sm roster fair start-table w-auto"),
            ui.div(ui.input_action_button("start_save", "Save starting point", class_="btn-primary"),
                   ui.input_action_button("start_clear", "Remove starting point", class_="btn-outline-danger")
                   if has else None,
                   class_="d-flex gap-2"),
        )

    def start_inputs():
        """{ra: {"weekday": n, "weekend": n, "sem_weekday": n, "sem_weekend": n}} from the form (the year's totals,
        and in the spring the part from this semester), or a message saying what's wrong."""
        ym = input.month()
        groups = [g for g, _ in start_groups(ym)]
        counts = {}
        for r in STORE.roster(team()):
            row = {"weekday": 0, "weekend": 0}
            for g in groups:
                for c in ("weekday", "weekend"):
                    v = input[sc_id(f"{g}_{c}", r)]()
                    if v is None or v != int(v) or not 0 <= v <= 500:
                        return f"{r}: {c} nights must be a whole number from 0 to 500"
                    row[c] += int(v)
                    if g == "this" and int(ym[5:]) <= 5:
                        row[f"sem_{c}"] = int(v)
            if row["weekday"] > 500 or row["weekend"] > 500:
                return f"{r}: at most 500 nights of each kind in all"
            counts[r] = row
        return counts

    @render.ui
    def start_preview():
        counts = start_inputs()
        if isinstance(counts, str):
            return ui.p(counts, class_="text-danger")
        if not counts:
            return None
        changed()
        t, ym = team(), input.month()
        if not STORE.start_counts(t, ym):
            # Nothing saved and the form still shows the running totals: the month uses carry-forward, so show the
            # balances the optimizer really starts from, not what saving these totals would give.
            year = STORE.nights_to_date(t, ym)["year"]
            untouched = all(x[c] == year.get(r, {}).get(c, 0) for r, x in counts.items() for c in ("weekday", "weekend"))
            if untouched:
                return carried_preview(t, ym, counts)
        current = {r: {c: x[c] for c in ("weekday", "weekend")} for r, x in counts.items()}
        bal = start_balances(current)

        def now(r, c):
            return ui.tags.td(current[r][c], class_="num gs" if c == "weekday" else "num")

        def catch_up(r, c):
            return ui.tags.td(f"{bal[r, c]:+.2f}".replace("-", "−"), class_="num gs" if c == "weekday" else "num")

        colors = team_colors(team(), STORE.roster(team()))
        rows = [ui.tags.tr(ui.tags.td(ui.HTML(tick(colors.get(r, "#64748b"))), r, class_="ra"),
                           now(r, "weekday"), now(r, "weekend"), catch_up(r, "weekday"), catch_up(r, "weekend"))
                for r in counts]
        avg = {c: sum(x[c] for x in current.values()) / len(current) for c in ("weekday", "weekend")}
        pair = (ui.tags.th("Weekday", class_="num gs"), ui.tags.th("Weekend", class_="num"))
        # An RA with no nights counts as having worked nothing, which is usually a new RA left at 0: the optimizer
        # would give them extra nights to catch up with the whole staff.
        zero = [r for r, x in current.items() if not any(x.values())]
        others = [x for r, x in current.items() if r not in zero]
        warn = None
        if zero and others and any(avg.values()):
            def b(r, c):
                return f"{bal[r, c]:+.2f}".replace("-", "−")
            rest = {c: round(sum(x[c] for x in others) / len(others)) for c in ("weekday", "weekend")}
            warn = ui.div(
                ui.strong(f"{', '.join(zero)} {'has' if len(zero) == 1 else 'have'} 0 nights."),
                " Saved like this, they count as having worked nothing this year: "
                + "; ".join(f"{r} would start at {b(r, 'weekday')} weekday and {b(r, 'weekend')} weekend"
                            for r in zero)
                + ", and the optimizer would give them extra nights to catch up. If they're new, enter about the "
                f"rest of the staff's average ({rest['weekday']} weekday, {rest['weekend']} weekend) so they start "
                "even.",
                class_="alert alert-warning py-2 mt-3")
        return ui.div(
            warn,
            ui.h6("Balances these numbers give", class_="mt-3"),
            ui.p(ui.tags.small(f"Staff average: {avg['weekday']:.2f} weekday and {avg['weekend']:.2f} weekend nights. "
                               "Catch-up balance = nights so far minus the staff average: +1.00 means one night more "
                               "than average, so that RA gets fewer this month."), class_="text-muted"),
            ui.tags.table(
                ui.tags.thead(
                    ui.tags.tr(ui.tags.th("RA", rowspan="2"),
                               ui.tags.th("Nights so far", colspan="2", class_="num gs"),
                               ui.tags.th("Catch-up balance", colspan="2", class_="num gs"), class_="grp"),
                    ui.tags.tr(*pair, *pair)),
                ui.tags.tbody(*rows), class_="table table-sm roster fair w-auto"),
        )

    def carried_preview(t, ym, counts):
        """The balances a month without a starting point really starts from: last month's carried forward (an RA who
        joined since starts even, at 0), or everyone even when last month isn't published."""
        inp, carried = STORE.month_input(t, ym)
        bal = inp.prior_balance
        new = [r for r in counts if carried and (r, "weekday") not in bal]
        if carried:
            src = (f"Nothing is saved here, so {month_label(ym)} starts from the balances carried forward from "
                   f"{month_label(carried)}. These are the balances the optimizer uses.")
        else:
            src = f"Nothing is saved here and {month_label(prev_ym(ym))} isn't published, so everyone starts even."
        if new:
            src += (f" {', '.join(new)} joined after {month_label(carried)}, so "
                    f"{'starts' if len(new) == 1 else 'start'} even at 0.00.")

        def b(r, c):
            return ui.tags.td(f"{bal.get((r, c), 0.0):+.2f}".replace("-", "−"),
                              class_="num gs" if c == "weekday" else "num")

        def n(r, c):
            return ui.tags.td(counts[r][c], class_="num gs" if c == "weekday" else "num")

        colors = team_colors(t, STORE.roster(t))
        pair = (ui.tags.th("Weekday", class_="num gs"), ui.tags.th("Weekend", class_="num"))
        return ui.div(
            ui.h6(f"Balances {month_label(ym)} starts from", class_="mt-3"),
            ui.p(ui.tags.small(src + " Saving a starting point above replaces them: each RA would then start at "
                               "their nights minus the staff average, so an RA who joined partway should be entered "
                               "near the average."), class_="text-muted"),
            ui.tags.table(
                ui.tags.thead(
                    ui.tags.tr(ui.tags.th("RA", rowspan="2"),
                               ui.tags.th("Nights so far", colspan="2", class_="num gs"),
                               ui.tags.th("Catch-up balance", colspan="2", class_="num gs"), class_="grp"),
                    ui.tags.tr(*pair, *pair)),
                ui.tags.tbody(*(ui.tags.tr(ui.tags.td(ui.HTML(tick(colors.get(r, "#64748b"))), r, class_="ra"),
                                           n(r, "weekday"), n(r, "weekend"), b(r, "weekday"), b(r, "weekend"))
                                for r in counts)),
                class_="table table-sm roster fair w-auto"),
        )

    def _start_changed(msg):
        d = draft()
        if d and d["key"] == key():
            draft.set(None)                 # the draft used the old starting balances
            ai_note.set(None)
        bump()
        ui.notification_show(msg + " Press Run optimization to use it.", type="message")

    @reactive.effect
    @reactive.event(input.start_save)
    def _start_save():
        if not grd_may_act():
            return
        counts = start_inputs()
        if isinstance(counts, str):
            fail(counts)
            return
        try:
            STORE.set_start_counts(team(), input.month(), counts)
        except Exception as e:      # bad numbers or the database failed: nothing was saved
            fail(f"Saving failed, nothing was saved: {e}")
            return
        _start_changed(f"Saved the starting point for {month_label(input.month())}.")

    @reactive.effect
    @reactive.event(input.start_clear)
    def _start_clear():
        if not grd_may_act():
            return
        try:
            STORE.set_start_counts(team(), input.month(), None)
        except Exception as e:
            fail(f"Removing failed: {e}")
            return
        _start_changed(f"Removed the starting point for {month_label(input.month())}.")

    # ---------------- GRD: team setup ----------------
    @reactive.calc
    def setup_team():
        w = grd()
        req(input.setup_staff() in w.team_ids)
        return input.setup_staff()

    @reactive.calc
    def roster_rows():
        changed()
        reactive.invalidate_later(REFRESH_SECONDS)
        return ACCOUNTS.roster_detail(grd(), setup_team())

    last_pick_names = {"names": None}

    @reactive.effect
    def _pick_choices():
        names = [r["name"] for r in roster_rows() if r["active"]]
        with reactive.isolate():
            current = input.pick_ra()
        if names == last_pick_names["names"] and current in names:
            return                                    # unchanged: keep the GRD's current choice
        last_pick_names["names"] = names
        ui.update_select("pick_ra", choices=names, selected=current if current in names else (names[0] if names else None))

    @render.ui
    def roster_box():
        rows = [r for r in roster_rows() if r["active"]]
        if not rows:
            return ui.p("No RAs yet. Add their names below.", class_="text-muted")
        t_setup = STORE.team(setup_team())
        colors = team_colors(t_setup, STORE.roster(t_setup))               # the same colour as on the calendar
        body = [ui.tags.tr(ui.tags.td(ui.HTML(tick(colors.get(r["name"], "#64748b"))), r["name"], class_="ra"),
                           ui.tags.td(r["email"] if r["user_id"] else ui.span("not joined yet", class_="text-muted")))
                for r in rows]
        return ui.div(ui.tags.table(ui.tags.thead(ui.tags.tr(ui.tags.th("Name"), ui.tags.th("Signed up as"))),
                                    ui.tags.tbody(*body), class_="table table-sm roster mb-1"),
                      ui.p(ui.tags.small(f"{sum(1 for r in rows if r['user_id'])} of {len(rows)} joined."),
                           class_="text-muted mb-0"))

    @render.ui
    def invite_box():
        changed()
        reactive.invalidate_later(REFRESH_SECONDS)
        tid = setup_team()
        inv = ACCOUNTS.staff_invite(grd(), tid)
        shown_link = new_invite()
        parts = [ui.p("Share this link with your RAs, for example in the staff group chat. Each RA opens it, picks "
                      "their name and sets a password. The app never sends email.", class_="small")]
        if inv:
            parts.append(ui.p(ui.span("Active", class_="status-pill published"),
                              f" until {inv['expires_at'].astimezone(LOCAL_TZ):%b %d}. ", class_="small mb-2"))
        else:
            parts.append(ui.p(ui.span("No active link", class_="status-pill none"), class_="small mb-2"))
        if shown_link and shown_link["team"] == tid:
            parts.append(link_field("invite_url", shown_link["url"],
                                    "Copy it now: for security it is shown only once. Making a new link turns this one "
                                    "off."))
        elif inv:
            parts.append(ui.p(ui.tags.small("The link was shown when it was made. Lost it? Make a new one; the old "
                                            "one stops working."), class_="text-muted"))
        parts.append(ui.div(
            ui.input_action_button("invite_btn", "Make a new link" if inv else "Make invite link",
                                   class_="btn-primary btn-sm"),
            *([ui.input_action_button("invite_off_btn", "Turn off", class_="btn-outline-danger btn-sm")] if inv else []),
            class_="d-flex gap-2 mt-2"))
        return ui.div(*parts)

    def setup_action(fn, done_msg=None):
        f = fresh()
        if f is None or not f.is_grd:
            return False
        try:
            fn(f)
        except (AuthError, PermissionError) as e:
            fail(str(e))
            return False
        except Exception:
            fail("That didn't work, nothing was changed. Try again in a minute.")
            return False
        bump()
        if done_msg:
            ui.notification_show(done_msg, type="message")
        return True

    @reactive.effect
    @reactive.event(input.invite_btn)
    def _make_invite():
        tid = setup_team()
        out = {}
        if setup_action(lambda f: out.update(token=ACCOUNTS.create_staff_invite(f, tid))):
            new_invite.set({"team": tid, "url": app_url(join=out["token"])})

    @reactive.effect
    @reactive.event(input.invite_off_btn)
    def _invite_off():
        tid = setup_team()
        if setup_action(lambda f: ACCOUNTS.turn_off_staff_invite(f, tid), "Invite link turned off."):
            new_invite.set(None)

    @reactive.effect
    @reactive.event(input.add_ra_btn)
    def _add_ra():
        tid = setup_team()
        name = input.new_ra()
        if setup_action(lambda f: ACCOUNTS.add_ra(f, tid, name), f"Added {name.strip()}."):
            ui.update_text("new_ra", value="")

    @reactive.effect
    @reactive.event(input.reset_btn)
    def _make_reset():
        tid, name = setup_team(), input.pick_ra()
        req(name)
        out = {}
        if setup_action(lambda f: out.update(token=ACCOUNTS.create_reset_link(f, tid, name))):
            new_reset.set({"team": tid, "title": f"Password reset link for {name}", "url": app_url(reset=out["token"]),
                           "note": "Send it to them yourself. It works once, for 24 hours, and is shown only now."})

    def claim_link(out):
        return {"title": f"Join link for {out['name']}", "url": app_url(join=out["token"]),
                "note": f"Send it to {out['name']} yourself. They pick their name and choose their own email and "
                        "password. It works once, for 14 days, and is shown only now."}

    @render.ui
    def reset_box():
        r = new_reset()
        if not r or r["team"] != setup_team():
            return None
        return ui.div(ui.p(ui.strong(r["title"]), class_="small mt-3 mb-0"), link_field("reset_url", r["url"], r["note"]))

    def confirm(kind, text, button):
        tid, name = setup_team(), input.pick_ra()
        req(name)
        pending.set((kind, tid, name))
        ui.modal_show(ui.modal(text.format(name=name), title="Are you sure?", easy_close=True, footer=ui.div(
            ui.modal_button("Cancel"),
            ui.input_action_button("confirm_btn", button.format(name=name), class_="btn-danger"),
            class_="d-flex gap-2")))

    def ask_replace(kind, tid, name):
        pending.set((kind, tid, name))
        ui.modal_show(ui.modal(
            ui.p(f"Who is taking over {name}'s spot? {name}'s account is deleted and they leave the roster; past "
                 f"calendars keep their name. The new RA takes over {name}'s catch-up balances and year-to-date "
                 "nights, and gets a one-time link to join with their own email and password."),
            ui.input_text("replace_name", "New RA's name", width="100%"),
            ui.p(ui.tags.small(f"To give {name} a fresh sign-in instead, enter {name} again."), class_="text-muted"),
            title=f"Replace {name}", easy_close=True, footer=ui.div(
                ui.modal_button("Cancel"),
                ui.input_action_button("replace_confirm_btn", "Replace and make link", class_="btn-primary"),
                class_="d-flex gap-2")))

    @reactive.effect
    @reactive.event(input.replace_btn)
    def _ask_replace():
        tid, name = setup_team(), input.pick_ra()
        req(name)
        ask_replace("replace", tid, name)

    @reactive.effect
    @reactive.event(input.replace_confirm_btn)
    def _replace():
        p = pending()
        if not p or p[0] not in ("replace", "admin_replace"):
            return
        kind, tid, old = p
        new = input.replace_name()
        out = {}
        act = setup_action if kind == "replace" else admin_action
        if not act(lambda f: out.update(ACCOUNTS.replace_ra(f, tid, old, new))):
            return                                  # the message says what to fix; the dialog stays open
        ui.modal_remove()
        pending.set(None)
        ui.notification_show(f"{old}'s sign-in was reset." if out["name"] == old
                             else f"{out['name']} takes over {old}'s spot and balances.", type="message")
        if kind == "replace":
            new_reset.set({"team": tid, **claim_link(out)})
        else:
            admin_claim.set(claim_link(out))

    @reactive.effect
    @reactive.event(input.remove_btn)
    def _ask_remove():
        confirm("remove", "{name} will be taken off the roster and their account, if any, deleted. Their past "
                          "schedules stay. You can add the name again later.",
                "Remove {name}")

    @reactive.effect
    @reactive.event(input.confirm_btn)
    def _confirmed():
        p = pending()
        ui.modal_remove()
        pending.set(None)
        if not p:
            return
        kind, tid, name = p
        if kind == "remove_grd":
            admin_action(lambda f: ACCOUNTS.remove_grd(f, tid), f"{name}'s GRD account removed.")
            return
        if kind == "admin_ra_remove":
            if admin_action(lambda f: ACCOUNTS.admin_remove_ra(f, tid, off_roster=True),
                            f"{name} removed from the roster."):
                admin_claim.set(None)
            return
        if kind == "remove":
            setup_action(lambda f: ACCOUNTS.remove_ra(f, tid, name), f"{name} removed from the roster.")
        new_reset.set(None)

    # ---------------- admin: GRD accounts and invite links ----------------
    admin_link = reactive.value(None)          # the GRD invite link just made, shown once
    admin_pick_last = {"ids": None}            # GRD choices last sent, so the 10-second refresh keeps the selection
    admin_ra_last = {"ids": None}              # the same for RA accounts
    admin_claim = reactive.value(None)         # the join link just made by replacing an RA, shown once

    def admin_action(fn, done_msg=None):
        f = fresh()
        if f is None or f.role != "admin":
            return False
        try:
            fn(f)
        except (AuthError, PermissionError) as e:
            fail(str(e))
            return False
        except Exception:
            fail("That didn't work, nothing was changed. Try again in a minute.")
            return False
        bump()
        if done_msg:
            ui.notification_show(done_msg, type="message")
        return True

    def staff_summary(staffs):
        return "no staff" if not staffs else "; ".join(staffs) if len(staffs) <= 3 else f"{len(staffs)} staffs"

    @reactive.calc
    def admin_overview():
        changed()
        reactive.invalidate_later(REFRESH_SECONDS)    # shows GRDs joining from their own sessions
        w = who()
        req(w is not None and w.role == "admin")
        return ACCOUNTS.grd_overview(w)

    @reactive.effect
    @reactive.event(input.admin_invite_btn)
    def _admin_invite():
        out = {}
        if admin_action(lambda f: out.update(token=ACCOUNTS.admin_grd_invite(f))):
            admin_link.set(app_url(join=out["token"]))

    @render.ui
    def admin_new_link():
        url = admin_link()
        if not url:
            return None
        return link_field("grd_link_url", url, "Send it to the GRD yourself. It works once, for 14 days, and is shown "
                                               "only now; if it's lost, turn it off and make a new one.")

    @render.ui
    def admin_invites():
        invites = admin_overview()["invites"]
        if not invites:
            return ui.p("No GRD links yet.", class_="small text-muted")
        rows = []
        for i in invites[:15]:
            off = (ui.tags.button("Turn off", type="button", class_="btn btn-sm btn-link text-danger p-0",
                                  onclick=f"Shiny.setInputValue('admin_invite_off', {int(i['id'])}, "
                                          "{priority: 'event'})")
                   if i["state"] == "open" else None)
            delete = ui.tags.button("Delete", type="button", class_="btn btn-sm btn-link text-secondary p-0",
                                    title="Remove this row. An open link stops working.",
                                    onclick=f"Shiny.setInputValue('admin_invite_del', {int(i['id'])}, "
                                            "{priority: 'event'})")
            rows.append(ui.tags.tr(ui.tags.td(fmt_time(i["created_at"])), ui.tags.td(fmt_time(i["expires_at"])),
                                   ui.tags.td(i["state"]),
                                   ui.tags.td(ui.div(off, delete, class_="d-flex gap-3"))))
        return ui.tags.table(
            ui.tags.thead(ui.tags.tr(ui.tags.th("Made"), ui.tags.th("Expires"), ui.tags.th("State"), ui.tags.th(""))),
            ui.tags.tbody(*rows), class_="table table-sm roster")

    @reactive.effect
    @reactive.event(input.admin_invite_off)
    def _admin_invite_off():
        iid = input.admin_invite_off()
        if not isinstance(iid, int):
            return
        if admin_action(lambda f: ACCOUNTS.turn_off_grd_invite(f, iid), "GRD invite link turned off."):
            admin_link.set(None)

    @reactive.effect
    @reactive.event(input.admin_invite_del)
    def _admin_invite_del():
        iid = input.admin_invite_del()
        if not isinstance(iid, int):
            return
        if admin_action(lambda f: ACCOUNTS.delete_grd_invite(f, iid), "GRD invite link deleted."):
            admin_link.set(None)

    @render.ui
    def admin_grds():
        accounts = admin_overview()["accounts"]
        rows = [ui.tags.tr(ui.tags.td(a.get("display_name") or ui.span("no name", class_="text-muted")),
                           ui.tags.td(a["email"]),
                           ui.tags.td("Admin (all staffs)" if a["role"] == "admin" else staff_summary(a["staffs"])),
                           ui.tags.td(fmt_time(a["created_at"])))
                for a in accounts]
        return ui.tags.table(
            ui.tags.thead(ui.tags.tr(ui.tags.th("Name"), ui.tags.th("Email"), ui.tags.th("Staff"),
                                     ui.tags.th("Joined"))),
            ui.tags.tbody(*rows), class_="table table-sm roster")

    @reactive.effect
    def _admin_pick_choices():
        grds = {a["user_id"]: (f"{a['display_name']} ({a['email']}), " if a.get("display_name") else f"{a['email']}, ")
                + staff_summary(a["staffs"])
                for a in admin_overview()["accounts"] if a["role"] == "grd"}
        with reactive.isolate():
            cur = isolated("admin_pick_grd")
        if list(grds) != admin_pick_last["ids"] or cur not in grds:
            admin_pick_last["ids"] = list(grds)
            ui.update_select("admin_pick_grd", choices=grds, selected=cur if cur in grds else next(iter(grds), None))

    @reactive.calc
    def admin_ra_overview():
        changed()
        reactive.invalidate_later(REFRESH_SECONDS)    # shows RAs joining from their own sessions
        w = who()
        req(w is not None and w.role == "admin")
        return ACCOUNTS.ra_overview(w)

    def ra_label(a):
        return a["name"] or "no roster name"

    @reactive.effect
    @reactive.event(input.admin_ra_area)
    def _admin_ra_staffs():
        area = input.admin_ra_area()
        staffs = ACCOUNTS.area_staffs(area) if area else {}
        ui.update_select("admin_ra_staff", choices={"": "All staffs", **staffs}, selected="")

    @reactive.calc
    def admin_ra_shown():
        """The RA accounts that match the area and staff filters."""
        area, staff = input.admin_ra_area(), input.admin_ra_staff()
        return [a for a in admin_ra_overview()
                if (not area or a["area"] == area) and (not staff or a["team_id"] == staff)]

    @render.ui
    def admin_ras():
        accounts = admin_ra_shown()
        if not accounts:
            return ui.p("No RA accounts yet." if not admin_ra_overview() else "No RA accounts match these filters.",
                        class_="small text-muted")

        def staff(a):
            if not a["staff"]:
                return ui.span("none", class_="text-muted")
            return a["staff"] if a["active"] else ui.span(a["staff"], " (off the roster)", class_="text-muted")

        rows = [ui.tags.tr(ui.tags.td(ra_label(a)), ui.tags.td(staff(a)), ui.tags.td(a["email"]),
                           ui.tags.td(fmt_time(a["created_at"]) if a["created_at"] else ""))
                for a in accounts]
        return ui.div(ui.tags.table(
            ui.tags.thead(ui.tags.tr(ui.tags.th("Name"), ui.tags.th("Staff"), ui.tags.th("Email"),
                                     ui.tags.th("Joined"))),
            ui.tags.tbody(*rows), class_="table table-sm roster"), class_="table-responsive")

    @reactive.effect
    def _admin_ra_choices():
        ras = {a["user_id"]: f"{ra_label(a)} ({a['staff'] or 'no staff'}), {a['email']}"
               for a in admin_ra_shown()}
        with reactive.isolate():
            cur = isolated("admin_pick_ra")
        if list(ras) != admin_ra_last["ids"] or cur not in ras:
            admin_ra_last["ids"] = list(ras)
            ui.update_select("admin_pick_ra", choices=ras, selected=cur if cur in ras else next(iter(ras), None))

    def confirm_admin_ra(kind, text, button):
        uid = input.admin_pick_ra()
        req(uid)
        a = next((x for x in admin_ra_overview() if x["user_id"] == uid), None)
        req(a)
        label = a["name"] or a["email"]
        pending.set((kind, uid, label))
        ui.modal_show(ui.modal(text.format(name=label), title="Are you sure?", easy_close=True, footer=ui.div(
            ui.modal_button("Cancel"),
            ui.input_action_button("confirm_btn", button.format(name=label), class_="btn-danger"),
            class_="d-flex gap-2")))

    @reactive.effect
    @reactive.event(input.admin_ra_replace_btn)
    def _admin_ra_replace():
        uid = input.admin_pick_ra()
        req(uid)
        a = next((x for x in admin_ra_overview() if x["user_id"] == uid), None)
        req(a)
        if not (a["team_id"] and a["active"]):
            fail("That account isn't on a roster. Use Remove from roster to delete it.")
            return
        ask_replace("admin_replace", a["team_id"], a["name"])

    @render.ui
    def admin_claim_box():
        r = admin_claim()
        if not r:
            return None
        return ui.div(ui.p(ui.strong(r["title"]), class_="small mt-3 mb-0"),
                      link_field("admin_claim_url", r["url"], r["note"]))

    @reactive.effect
    @reactive.event(input.admin_ra_remove_btn)
    def _admin_ra_remove():
        confirm_admin_ra("admin_ra_remove",
                         "{name} will be taken off the roster and their account deleted. Their past schedules stay. "
                         "The name can be added again later in Team setup.",
                         "Remove {name}")

    @reactive.effect
    @reactive.event(input.admin_staff_btn)
    def _admin_staff():
        uid, staff = input.admin_pick_grd(), input.admin_staff()
        req(uid)
        if not staff:
            fail("Pick a staff first.")
            return
        admin_action(lambda f: ACCOUNTS.set_grd_staff(f, uid, staff), f"Staff changed to {STORE.team(staff)['name']}.")

    @reactive.effect
    @reactive.event(input.admin_remove_btn)
    def _admin_remove():
        uid = input.admin_pick_grd()
        req(uid)
        acct = STORE.get_account(uid)
        req(acct)
        label = acct.get("display_name") or acct["email"]
        pending.set(("remove_grd", uid, label))
        ui.modal_show(ui.modal(
            f"{label}'s GRD account will be deleted and they won't be able to sign in. Their staffs' rosters, "
            "availability and schedules stay. You can invite them again later.",
            title="Are you sure?", easy_close=True, footer=ui.div(
                ui.modal_button("Cancel"),
                ui.input_action_button("confirm_btn", "Remove GRD", class_="btn-danger"),
                class_="d-flex gap-2")))

    # ---------------- RA ----------------
    @reactive.calc
    def ra_frame():
        w = who()
        req(w is not None and w.role == "ra")
        t = STORE.team(w.ra_team)
        dates, cov = STORE.month_frame(t, input.ra_month())
        return t, dates, cov, w.ra_name

    @render.ui
    def ra_form():
        changed()
        t, dates, cov, me = ra_frame()
        marks = STORE.marks_for(t, input.ra_month())
        done = STORE.submissions(t, input.ra_month()).get(me)
        target = STORE.target_date(t, input.ra_month())
        due = f" Please submit by {target:%a %b %d}." if target else ""
        return ui.div(
            ui.p(ui.tags.small(f"{month_label(input.ra_month())}. Last submitted: {done or 'not yet'}.{due}"),
                 class_="text-muted"),
            mark_grid(dates, cov, {d: marks.get((me, d), AVAILABLE) for d in dates}, "av"),
        )

    @reactive.effect
    @reactive.event(input.ra_all_available)
    def _all_available():
        _, dates, cov, _ = ra_frame()
        for d in dates:
            if cov[d] > 0:
                ui.update_select(field_id(d, "av"), selected=AVAILABLE)

    @reactive.effect
    @reactive.event(input.ra_submit)
    def _submit():
        f = fresh()
        if f is None or f.role != "ra":
            return
        t, dates, cov, _ = ra_frame()
        ra_marks = {d: input[field_id(d, "av")]() for d in dates if cov[d] > 0}
        try:
            STORE.submit(t, input.ra_month(), f.ra_name, ra_marks)     # always the signed-in RA's own name
        except Exception as e:      # database unreachable or a save failed: nothing was saved
            fail(f"Submitting failed, nothing was saved: {e}")
            return
        bump()
        p = sum(v == PREFERRED for v in ra_marks.values())
        u = sum(v == UNAVAILABLE for v in ra_marks.values())
        ui.notification_show(f"Submitted: {p} Preferred, {u} Unavailable, the rest Available.", type="message")

    @render.ui
    def ra_published():
        changed()
        t, _, _, _ = ra_frame()
        pub = STORE.published(t, input.ra_month())
        if not pub:
            return ui.p("Not published yet. Your GRD publishes the calendar after running the optimizer.",
                        class_="text-muted")
        return ui.HTML(calendar_html(pub["inp"], pub["result"]["assignments"],
                                     colors=team_colors(t, pub["inp"].ras)))


app = App(app_ui, server, static_assets=Path(__file__).resolve().parent / "www")
