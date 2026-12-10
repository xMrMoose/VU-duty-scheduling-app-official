"""Tests for the data stores. Each test runs against the in-memory store, and against Supabase Postgres when
DATABASE_URL is set (in .env or the environment). The Postgres run uses a throwaway schema, duty_test_<random>,
that is dropped afterwards, so the app's own data is never touched.

Run from the app folder:  python -m pytest -q
"""
import sys
import uuid
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scheduler.model import AVAILABLE, CATEGORIES, PREFERRED, UNAVAILABLE, category  # noqa: E402
from stores import MemoryStore, database_url  # noqa: E402
from stores.base import EXTRA_WEEKEND, START, academic_year, semester_of, start_balances, ym_dates  # noqa: E402

DEMO = "demo-hall"                 # Demo Hall Staff, the made-up staff the demo accounts use
DB_URL = database_url()
BACKENDS = ["memory"] + (["postgres"] if DB_URL else [])


@pytest.fixture(params=BACKENDS)
def store(request):
    if request.param == "memory":
        yield MemoryStore()
        return
    from db.setup import apply_schema, drop_schema, load_staffs
    from stores.postgres import PostgresStore
    schema = f"duty_test_{uuid.uuid4().hex[:10]}"
    apply_schema(DB_URL, schema)
    load_staffs(DB_URL, schema)
    s = PostgresStore(DB_URL, schema=schema, max_connections=2)
    try:
        yield s
    finally:
        s.close()
        drop_schema(DB_URL, schema)


def reopen(store):
    """The same data seen by a new app instance (Postgres), or the same object (memory has nothing to reopen)."""
    if isinstance(store, MemoryStore):
        return store
    from stores.postgres import PostgresStore
    return PostgresStore(DB_URL, schema=store.schema, max_connections=1)


def open_nights(store, team, ym):
    dates, cov = store.month_frame(team, ym)
    return [d for d in dates if cov[d] > 0]


def test_only_demo_hall_staff_starts_with_demo_fill():
    """The rows db/setup.py writes for new staffs: real staffs never start with made-up RAs. This checks the rows, not
    the store fixture, because the in-memory store turns demo fill on for every staff on purpose (local demo mode)."""
    from db.setup import staff_rows
    rows = staff_rows()
    assert len(rows) == 16                                          # 15 real staffs and the demo staff
    assert [r["id"] for r in rows if r["demo_fill"]] == [DEMO]


def test_staffs_and_demo_roster(store):
    teams = store.teams()
    assert len(teams) == 16                                         # 15 real staffs and the demo staff
    assert [(t["id"], t["area"], t["name"]) for t in teams if t["area"] == "Demo Campus"] == \
        [(DEMO, "Demo Campus", "Demo Hall Staff")]
    gc = store.team(DEMO)
    assert gc["staff_size"] == 6 and gc["weekday_coverage"] == 1 and gc["weekend_coverage"] == 2
    assert store.roster(gc) == ["Ana", "Brooke", "Chris", "Diego", "Emma", "Finn"]
    assert store.roster(gc) == ["Ana", "Brooke", "Chris", "Diego", "Emma", "Finn"]   # not added twice


def test_demo_availability_fills_open_nights_once(store):
    gc = store.team(DEMO)
    marks = store.marks_for(gc, "2026-11")
    nights = open_nights(store, gc, "2026-11")
    assert set(marks) == {(r, d) for r in store.roster(gc) for d in nights}     # no break nights
    assert store.submissions(gc, "2026-11") == {r: "demo data" for r in store.roster(gc)}
    assert store.marks_for(gc, "2026-11") == marks                              # same on the next read


def test_submit_replaces_marks_and_bad_submissions_save_nothing(store):
    gc = store.team(DEMO)
    nights = open_nights(store, gc, "2026-12")
    store.marks_for(gc, "2026-12")
    mine = {d: PREFERRED if i % 2 else UNAVAILABLE for i, d in enumerate(nights)}
    store.submit(gc, "2026-12", "Ana", mine)
    again = reopen(store)
    got = again.marks_for(gc, "2026-12")
    assert {d: got["Ana", d] for d in nights} == mine
    assert again.submissions(gc, "2026-12")["Ana"] != "demo data"
    with pytest.raises(ValueError):
        store.submit(gc, "2026-12", "Ana", dict(list(mine.items())[:-1]))       # a night missing
    with pytest.raises(ValueError):
        store.submit(gc, "2026-12", "Zed", mine)                                 # not on the roster
    with pytest.raises(ValueError):
        store.submit(gc, "2026-12", "Ana", {d: "X" for d in nights})           # not P, A or U
    assert {d: store.marks_for(gc, "2026-12")["Ana", d] for d in nights} == mine


def test_demo_data_never_replaces_a_real_submission(store):
    gc = store.team(DEMO)
    nights = open_nights(store, gc, "2027-01")
    mine = {d: AVAILABLE for d in nights}
    store.submit(gc, "2027-01", "Brooke", mine)                                  # before any demo fill
    marks = store.marks_for(gc, "2027-01")                                       # fills the other five
    assert {d: marks["Brooke", d] for d in nights} == mine
    assert store.submissions(gc, "2027-01")["Brooke"] != "demo data"


def test_publish_round_trip_and_carry_forward(store):
    gc = store.team(DEMO)
    sep = store.run(gc, "2026-09")
    store.publish(sep)
    pub = reopen(store).published(gc, "2026-09")
    assert pub["result"]["assignments"] == sep["result"]["assignments"]
    assert pub["result"]["uncovered"] == sep["result"]["uncovered"]
    assert pub["result"]["diagnosis"] == sep["result"]["diagnosis"]
    assert pub["result"]["stages"] == sep["result"]["stages"]
    assert pub["inp"].availability == sep["inp"].availability
    assert pub["inp"].coverage == sep["inp"].coverage
    for r in sep["inp"].ras:
        for c in CATEGORIES:
            assert pub["balances"][r, c] == pytest.approx(sep["ledger"][r]["balance"][c], abs=1e-4)
            assert pub["ledger"][r]["balance"][c] == pytest.approx(sep["ledger"][r]["balance"][c], abs=1e-4)
    inp, carried = reopen(store).month_input(gc, "2026-10")
    assert carried == "2026-09"
    assert inp.prior_balance == pytest.approx(pub["balances"])
    assert inp.prior_assignments == sep["result"]["assignments"]


def test_uncovered_nights_and_diagnosis_survive_saving(store):
    gc = store.team(DEMO)
    nights = open_nights(store, gc, "2026-11")
    store.marks_for(gc, "2026-11")
    short = date(2026, 11, 6)                                                     # a Friday: needs 2
    for r in store.roster(gc):
        mark = AVAILABLE if r == "Ana" else UNAVAILABLE
        store.submit(gc, "2026-11", r, {d: (mark if d == short else AVAILABLE) for d in nights})
    draft = store.run(gc, "2026-11")
    assert draft["result"]["uncovered"] == {short: 1}
    store.publish(draft)
    pub = reopen(store).published(gc, "2026-11")
    assert pub["result"]["uncovered"] == {short: 1}
    assert pub["result"]["diagnosis"] == draft["result"]["diagnosis"]
    assert pub["result"]["diagnosis"][0]["type"] == "shortage"


def test_republish_replaces_the_earlier_version(store):
    gc = store.team(DEMO)
    store.publish(store.run(gc, "2026-09"))
    nights = open_nights(store, gc, "2026-09")
    for r in store.roster(gc):
        store.submit(gc, "2026-09", r, {d: AVAILABLE for d in nights})
    second = store.run(gc, "2026-09")
    store.publish(second)
    pub = reopen(store).published(gc, "2026-09")
    assert pub["result"]["assignments"] == second["result"]["assignments"]
    assert pub["inp"].availability == second["inp"].availability


def test_failed_publish_saves_nothing_and_keeps_the_earlier_version(store):
    if isinstance(store, MemoryStore):
        pytest.skip("transactions are a database feature")
    gc = store.team(DEMO)
    first = store.run(gc, "2026-09")
    store.publish(first)
    bad = store.run(gc, "2026-10")
    record = {
        "ras": list(bad["inp"].ras), "coverage": dict(bad["inp"].coverage),
        "availability": dict(bad["inp"].availability), "assignments": bad["result"]["assignments"],
        "result": {k: v for k, v in bad["result"].items() if k != "assignments"},
        "balances": {("Ana", "holiday"): 1.0}, "carried_from": None,             # breaks a check in the last step
    }
    with pytest.raises(Exception):
        store._save_published(DEMO, "2026-10", record)
    assert store.published(gc, "2026-10") is None                                # nothing half-saved
    with pytest.raises(Exception):
        store._save_published(DEMO, "2026-09", record)                             # failed republish of September
    pub = store.published(gc, "2026-09")
    assert pub["result"]["assignments"] == first["result"]["assignments"]        # the earlier version is intact


def test_result_json_round_trip():
    from stores.postgres import decode_result, encode_result
    result = {
        "uncovered": {date(2026, 11, 6): 1},
        "diagnosis": [{"date": date(2026, 11, 6), "needed": 2, "assigned": ["Ana"], "uncovered": 1,
                       "available": ["Ana"], "type": "shortage", "reason": "needs 2, only 1 available"}],
        "stages": [("1 coverage: uncovered RA-nights", 1, "OPTIMAL")],
        "share": {"weekend": 2.0, "weekday": 3.33},
    }
    import json
    assert decode_result(json.loads(json.dumps(encode_result(result)))) == result


def test_target_date_and_submission_tracking(store):
    gc = store.team(DEMO)
    store.roster(gc)                                     # seed the demo roster
    real = {**gc, "demo_fill": False}                    # act like a real staff: no made-up availability
    ym = "2026-12"
    assert store.target_date(real, ym) is None
    store.set_target_date(real, ym, date(2026, 11, 20))
    assert reopen(store).target_date(real, ym) == date(2026, 11, 20)
    store.set_target_date(real, ym, date(2026, 11, 22))  # changing it replaces the old date
    assert store.target_date(real, ym) == date(2026, 11, 22)

    nights = open_nights(store, real, ym)
    store.submit(real, ym, "Ana", {d: AVAILABLE for d in nights})                    # submitted today: late
    store.submit(real, ym, "Brooke", {d: PREFERRED for d in nights}, source="grd")   # entered by the GRD
    st = store.submission_status(real, ym, today=date(2026, 11, 25))
    rows = {x["ra"]: x for x in st["rows"]}
    assert st["target"] == date(2026, 11, 22) and (st["done"], st["total"]) == (2, 6)
    assert rows["Ana"]["submitted"] and rows["Ana"]["late"] and rows["Ana"]["source"] == "ra"
    assert rows["Brooke"]["source"] == "grd"
    assert not rows["Chris"]["submitted"] and rows["Chris"]["overdue"]
    early = store.submission_status(real, ym, today=date(2026, 11, 21))
    assert not any(x["overdue"] for x in early["rows"])
    assert store.missing_submissions(real, ym) == ["Chris", "Diego", "Emma", "Finn"]
    assert len(store.run_blockers(real, ym)) == 1 and "Chris, Diego, Emma, Finn" in store.run_blockers(real, ym)[0]
    store.set_target_date(real, ym, None)
    assert store.target_date(real, ym) is None


def test_optimizer_waits_for_the_full_staff_and_every_submission(store):
    gc = store.team(DEMO)
    store.roster(gc)
    real = {**gc, "demo_fill": False}                    # act like a real staff: no made-up availability
    ym = "2026-12"
    nights = open_nights(store, real, ym)
    for r in ["Ana", "Brooke", "Chris", "Diego", "Emma"]:
        store.submit(real, ym, r, {d: AVAILABLE for d in nights})
    store.deactivate_ra(DEMO, "Finn")                    # 5 on the roster of a 6-RA staff, all 5 submitted
    st = store.submission_status(real, ym)
    assert (st["done"], st["total"], st["not_on_roster"]) == (5, 6, 1)
    assert store.missing_submissions(real, ym) == []
    blockers = store.run_blockers(real, ym)
    assert len(blockers) == 1 and "only 5 are on the roster" in blockers[0]
    store.add_ra(DEMO, "Rowan")                          # the 6th RA joins but hasn't submitted
    assert store.submission_status(real, ym)["not_on_roster"] == 0
    assert "Rowan" in store.run_blockers(real, ym)[0]
    store.submit(real, ym, "Rowan", {d: AVAILABLE for d in nights}, source="grd")
    assert store.run_blockers(real, ym) == []


def test_run_keeps_locks_and_blocks(store):
    gc = store.team(DEMO)
    first = store.run(gc, "2026-11")["result"]["assignments"]
    nights = sorted(d for d, rs in first.items() if rs)
    d1, d2 = nights[3], nights[10]
    keep = next(r for r in store.roster(gc) if r not in first[d1] and (r, d1) in
                {k for k, v in store.marks_for(gc, "2026-11").items() if v != UNAVAILABLE})
    drop = first[d2][0]
    d = store.run(gc, "2026-11", locked={(keep, d1)}, blocked={(drop, d2)})
    assert keep in d["result"]["assignments"][d1] and drop not in d["result"]["assignments"][d2]
    assert d["inp"].locked == {(keep, d1)} and d["inp"].blocked == {(drop, d2)}
    store.publish(d)                                     # a run with locks publishes like any other
    assert keep in reopen(store).published(gc, "2026-11")["result"]["assignments"][d1]


def test_starting_point_from_nights_worked(store):
    """A staff that starts using the app in January: the GRD enters nights worked so far, and January starts from
    each RA's nights minus the staff average."""
    gc = store.team(DEMO)
    roster = store.roster(gc)                             # Ana Brooke Chris Diego Emma Finn
    assert store.counts_so_far(gc, "2027-01") == {r: {"weekday": 0, "weekend": 0} for r in roster}
    counts = {r: {"weekday": 12 + i % 3, "weekend": 6 + (i == 0)} for i, r in enumerate(roster)}
    store.set_start_counts(gc, "2027-01", counts)
    again = reopen(store)
    assert again.start_counts(gc, "2027-01") == counts
    assert again.counts_so_far(gc, "2027-01") == counts

    inp, carried = store.month_input(gc, "2027-01")
    assert carried == "start"
    avg_wd = sum(c["weekday"] for c in counts.values()) / len(counts)
    assert inp.prior_balance["Ana", "weekday"] == pytest.approx(12 - avg_wd, abs=1e-4)
    assert inp.prior_balance["Ana", "weekend"] == pytest.approx(7 - 37 / 6, abs=1e-4)
    assert sum(inp.prior_balance[r, "weekend"] for r in roster) == pytest.approx(0, abs=1e-3)

    # Publishing January carries from the starting point, and the published view starts from the same balances
    # even if the starting point is changed afterwards.
    d = store.run(gc, "2027-01")
    assert d["carried_from"] == "start"
    store.publish(d)
    store.set_start_counts(gc, "2027-01", {r: {"weekday": 0, "weekend": 0} for r in roster})
    pub = reopen(store).published(gc, "2027-01")
    assert pub["carried_from"] == "start"
    for r in roster:
        for c in CATEGORIES:
            assert pub["ledger"][r]["balance"][c] == pytest.approx(d["ledger"][r]["balance"][c], abs=1e-3)
            assert pub["inp"].prior_balance.get((r, c), 0) == pytest.approx(d["inp"].prior_balance[r, c], abs=1e-3)

    # February carries forward from January as usual, and the running totals add January's nights.
    _, carried = store.month_input(gc, "2027-02")
    assert carried == "2027-01"
    store.set_start_counts(gc, "2027-01", counts)
    so_far = store.counts_so_far(gc, "2027-02")
    jan = d["ledger"]
    assert so_far["Ana"] == {c: counts["Ana"][c] + jan["Ana"]["count"][c] for c in CATEGORIES}

    # Removing the starting point goes back to "no carry-forward" (December isn't published).
    store.set_start_counts(gc, "2027-01", None)
    assert store.start_counts(gc, "2027-01") == {}
    assert store.month_input(gc, "2027-01")[1] is None


def test_starting_point_overrides_carry_forward_and_is_validated(store):
    gc = store.team(DEMO)
    roster = store.roster(gc)
    store.publish(store.run(gc, "2026-09"))
    sep = store.published(gc, "2026-09")["ledger"]
    assert store.month_input(gc, "2026-10")[1] == "2026-09"
    so_far = store.counts_so_far(gc, "2026-10")                     # prefilled from September's nights
    assert so_far == {r: dict(sep[r]["count"]) for r in roster}
    fixed = {**so_far, "Ana": {"weekday": so_far["Ana"]["weekday"] + 2, "weekend": so_far["Ana"]["weekend"]}}
    store.set_start_counts(gc, "2026-10", fixed)                    # a correction: Ana covered 2 more nights
    inp, carried = store.month_input(gc, "2026-10")
    assert carried == "start" and inp.prior_balance["Ana", "weekday"] > 1
    assert inp.prior_assignments                                    # back-to-back rules still see September

    for bad in ({"Zed": {"weekday": 1, "weekend": 1}},             # not on the roster
                {"Ana": {"weekday": -1, "weekend": 0}},             # negative
                {"Ana": {"weekday": 1.5, "weekend": 0}},            # not a whole number
                {"Ana": {"weekday": 1}},                            # missing weekend
                {}):
        with pytest.raises(ValueError):
            store.set_start_counts(gc, "2026-10", bad)
    assert store.start_counts(gc, "2026-10") == fixed                # nothing changed by the bad saves


def test_edit_published_month_and_carry_forward(store):
    gc = store.team(DEMO)
    for ym in ("2026-09", "2026-10", "2026-11"):
        store.publish(store.run(gc, ym))
    sep = store.published(gc, "2026-09")
    nov_before = store.published(gc, "2026-11")["balances"]

    # Give Ana one more September night by taking one from Brooke: a rule may break, but it still saves.
    d = next(d for d, rs in sorted(sep["result"]["assignments"].items()) if "Brooke" in rs and "Ana" not in rs)
    change = {d: ["Ana" if r == "Brooke" else r for r in sep["result"]["assignments"][d]]}
    prev = store.preview_edit(gc, "2026-09", change)
    assert prev["changed"] == [d]
    assert store.published(gc, "2026-09")["result"]["assignments"][d] == sep["result"]["assignments"][d]  # not saved
    entry = store.edit_published(gc, "2026-09", change, by="grd@example.com", note="Ana covered for Brooke")
    assert entry["recalculated"] == ["2026-10", "2026-11"]
    assert entry["changes"][0]["night"] == d.isoformat() and entry["note"] == "Ana covered for Brooke"

    again = reopen(store)
    sep2 = again.published(gc, "2026-09")
    assert sep2["result"]["assignments"][d] == change[d]
    assert sep2["published_at"] == sep["published_at"]                     # editing isn't republishing
    assert sep2["result"]["edits"][-1]["by"] == "grd@example.com"
    c = sep2["inp"].cat(d)
    assert sep2["balances"]["Ana", c] == pytest.approx(sep["balances"]["Ana", c] + 1, abs=1e-3)
    assert sep2["balances"]["Brooke", c] == pytest.approx(sep["balances"]["Brooke", c] - 1, abs=1e-3)
    # The +1/-1 carries through October into November's saved balances; their calendars are unchanged.
    nov = again.published(gc, "2026-11")
    assert nov["balances"]["Ana", c] == pytest.approx(nov_before["Ana", c] + 1, abs=1e-3)
    assert nov["balances"]["Brooke", c] == pytest.approx(nov_before["Brooke", c] - 1, abs=1e-3)
    # December (not published) starts from the new November balances.
    inp, carried = again.month_input(gc, "2026-12")
    assert carried == "2026-11" and inp.prior_balance["Ana", c] == pytest.approx(nov["balances"]["Ana", c], abs=1e-3)


def test_edit_warns_but_saves_rule_breaks_and_refuses_bad_input(store):
    gc = store.team(DEMO)
    store.publish(store.run(gc, "2026-11"))
    pub = store.published(gc, "2026-11")
    a = pub["result"]["assignments"]
    # Put the RA from one night on the next night too: back-to-back.
    d = next(d for d in sorted(a) if a[d] and a.get(date.fromordinal(d.toordinal() + 1)))
    nxt = date.fromordinal(d.toordinal() + 1)
    ra = a[d][0]
    change = {nxt: [ra] + [r for r in a[nxt] if r != ra][: len(a[nxt]) - 1]}
    prev = store.preview_edit(gc, "2026-11", change)
    assert any("back-to-back" in p for p in prev["new_problems"])
    entry = store.edit_published(gc, "2026-11", change, by="grd@example.com")
    assert any("back-to-back" in p for p in entry["problems"])               # recorded, not refused

    # Leaving a night empty is allowed and shows as uncovered.
    empty = store.edit_published(gc, "2026-11", {d: []}, by="grd@example.com")
    assert any("0 on duty" in p for p in empty["problems"])
    assert reopen(store).published(gc, "2026-11")["result"]["uncovered"][d] == pub["inp"].coverage[d]

    for bad in ({d: ["Zed"]}, {d: [ra, ra]}, {date(2026, 12, 1): [ra]}, {date(2026, 11, 26): [ra]}):   # 11/26: break
        with pytest.raises(ValueError):
            store.edit_published(gc, "2026-11", bad, by="grd@example.com")
    with pytest.raises(ValueError):
        store.edit_published(gc, "2026-11", {}, by="grd@example.com")       # nothing changed
    with pytest.raises(ValueError):
        store.preview_edit(gc, "2026-12", {d: [ra]})                         # not published
    assert len(reopen(store).published(gc, "2026-11")["result"]["edits"]) == 2


def test_republishing_recalculates_later_months(store):
    gc = store.team(DEMO)
    for ym in ("2026-09", "2026-10"):
        store.publish(store.run(gc, ym))
    oct_before = store.published(gc, "2026-10")["balances"]
    sep = store.run(gc, "2026-09", blocked={("Ana", d) for d in ym_dates("2026-09")})     # Ana off all September
    assert store.publish(sep) == ["2026-10"]
    oct_after = reopen(store).published(gc, "2026-10")["balances"]
    assert oct_after["Ana", "weekday"] < oct_before["Ana", "weekday"]


def month_counts(store, team, yms):
    """Weekday and weekend nights per RA in some published months, the way the app counts them."""
    out: dict = {}
    for ym in yms:
        for d, rs in store.published(team, ym)["result"]["assignments"].items():
            for r in rs:
                out.setdefault(r, {c: 0 for c in CATEGORIES})[category(d, EXTRA_WEEKEND)] += 1
    return out


def plus(*parts):
    out: dict = {}
    for part in parts:
        for r, x in part.items():
            for c, n in x.items():
                if c in CATEGORIES and n:
                    out.setdefault(r, {k: 0 for k in CATEGORIES})[c] += n
    return out


def test_semester_and_year_to_date_from_published_months(store):
    gc = store.team(DEMO)
    assert semester_of("2026-11") == ("Fall 2026", ["2026-08", "2026-09", "2026-10", "2026-11", "2026-12"])
    assert semester_of("2027-02") == ("Spring 2027", ["2027-01", "2027-02", "2027-03", "2027-04", "2027-05"])
    assert academic_year("2027-02")[0] == "2026–27" and academic_year("2026-09") == academic_year("2027-05")
    assert store.nights_to_date(gc, "2026-09") == {"semester": {}, "year": {}}
    store.publish(store.run(gc, "2026-09"))
    store.run(gc, "2026-10")                                            # October drafted but never published
    sep = month_counts(store, gc, ["2026-09"])
    assert reopen(store).nights_to_date(gc, "2026-11") == {"semester": sep, "year": sep}
    for ym in ("2026-10", "2026-11", "2026-12", "2027-01"):
        store.publish(store.run(gc, ym))
    fall = month_counts(store, gc, ["2026-09", "2026-10", "2026-11", "2026-12"])
    feb = store.nights_to_date(gc, "2027-02")
    assert feb["semester"] == month_counts(store, gc, ["2027-01"])     # Spring starts over in January
    assert feb["year"] == plus(fall, feb["semester"])                   # the year keeps the fall


def test_starting_point_split_by_semester(store):
    gc = store.team(DEMO)
    roster = store.roster(gc)
    # Starting in January: the GRD enters the fall's nights. Spring starts at 0, the year at the fall.
    fall = {r: {"weekday": 10 + i, "weekend": 6} for i, r in enumerate(roster)}
    store.set_start_counts(gc, "2027-01", fall)
    assert reopen(store).nights_to_date(gc, "2027-01") == {"semester": {}, "year": fall}
    store.publish(store.run(gc, "2027-01"))
    jan = month_counts(store, gc, ["2027-01"])
    assert store.nights_to_date(gc, "2027-02") == {"semester": jan, "year": plus(fall, jan)}
    # Starting in February instead: the year's nights, with the part already worked this semester apart.
    feb = {r: {"weekday": 13, "weekend": 7, "sem_weekday": 3, "sem_weekend": 1} for r in roster}
    store.set_start_counts(gc, "2027-02", feb)
    again = reopen(store)
    assert again.start_counts(gc, "2027-02") == feb
    to_date = again.nights_to_date(gc, "2027-02")                       # the February starting point replaces January
    assert to_date["semester"] == {r: {"weekday": 3, "weekend": 1} for r in roster}
    assert to_date["year"] == {r: {"weekday": 13, "weekend": 7} for r in roster}
    # A starting point in the fall is all this semester.
    store.set_start_counts(gc, "2026-10", {r: {"weekday": 4, "weekend": 2} for r in roster})
    assert store.nights_to_date(gc, "2026-10")["semester"] == {r: {"weekday": 4, "weekend": 2} for r in roster}
    for bad in ({roster[0]: {"weekday": 2, "weekend": 2, "sem_weekday": 3, "sem_weekend": 0}},   # more than the year
                {roster[0]: {"weekday": 2, "weekend": 2, "sem_nights": 1}}):                     # unknown key
        with pytest.raises(ValueError):
            store.set_start_counts(gc, "2027-03", bad)


def test_a_new_ra_entered_at_the_staff_average_starts_even(store):
    gc = store.team(DEMO)
    roster = store.roster(gc)
    new = roster[-1]
    # New this semester: the GRD enters the staff's 12 and 8 nights for them too, so everyone starts even.
    counts = {r: {"weekday": 12, "weekend": 8} for r in roster}
    store.set_start_counts(gc, "2027-01", counts)
    again = reopen(store)
    assert again.start_counts(gc, "2027-01") == counts
    inp, carried = again.month_input(gc, "2027-01")
    assert carried == START
    assert all(inp.prior_balance.get((r, c), 0) == 0 for r in roster for c in CATEGORIES)     # everyone even
    # Entered at 6 weekday nights instead: 6 below the staff, so they catch up.
    counts[new] = {"weekday": 6, "weekend": 8}
    store.set_start_counts(gc, "2027-01", counts)
    inp, _ = store.month_input(gc, "2027-01")
    assert inp.prior_balance[new, "weekday"] < 0 < inp.prior_balance[roster[0], "weekday"]
    # The separate "current balance" is gone: the nights entered are the only numbers fairness uses.
    with pytest.raises(ValueError):
        store.set_start_counts(gc, "2027-02", {new: {"weekday": 0, "weekend": 0, "fair_weekday": 12}})


def test_february_carries_forward_januarys_starting_point_plus_its_nights(store):
    gc = store.team(DEMO)
    roster = store.roster(gc)
    fall = {r: {"weekday": 10 + i, "weekend": 6 + i % 2} for i, r in enumerate(roster)}
    store.set_start_counts(gc, "2027-01", fall)
    jan = store.run(gc, "2027-01")
    store.publish(jan)
    feb, carried = store.month_input(gc, "2027-02")
    assert carried == "2027-01"
    begin = start_balances(fall)
    for r in roster:
        for c in CATEGORIES:
            worked = jan["ledger"][r]["count"][c]
            assert feb.prior_balance[r, c] == pytest.approx(begin[r, c] + worked - jan["inp"].share(c), abs=1e-3)
    assert store.nights_to_date(gc, "2027-02")["year"] == plus(fall, month_counts(store, gc, ["2027-01"]))


def test_a_new_ra_takes_over_the_replaced_ras_balances_and_nights(store):
    gc = store.team(DEMO)
    for ym in ("2026-09", "2026-10"):
        if store.published(gc, ym) is None:
            store.publish(store.run(gc, ym))
    oct_ = store.published(gc, "2026-10")
    before = store.nights_to_date(gc, "2026-11")["year"]["Ana"]
    so_far = store.counts_so_far(gc, "2026-11")["Ana"]
    store.replace_ra(gc["id"], "Ana", "Gia")

    inp, carried = store.month_input(gc, "2026-11")
    assert carried == "2026-10" and "Gia" in inp.ras and "Ana" not in inp.ras
    for c in CATEGORIES:
        assert inp.prior_balance["Gia", c] == pytest.approx(oct_["balances"]["Ana", c], abs=1e-4)
    assert store.nights_to_date(gc, "2026-11")["year"]["Gia"] == before
    assert store.counts_so_far(gc, "2026-11")["Gia"] == so_far
    assert any("Ana" in rs for rs in store.published(gc, "2026-10")["result"]["assignments"].values())  # history

    # Replaced again before working a month: the spot's balance still carries to whoever holds it now.
    store.replace_ra(gc["id"], "Gia", "Hugo")
    inp, _ = store.month_input(gc, "2026-11")
    assert inp.prior_balance["Hugo", "weekday"] == pytest.approx(oct_["balances"]["Ana", "weekday"], abs=1e-4)
    with pytest.raises(ValueError):
        store.replace_ra(gc["id"], "Hugo", "Ana")                       # the staff had that name before


def test_balances_carry_forward_across_the_academic_year(store):
    gc = store.team(DEMO)
    for ym in ("2026-09", "2026-10", "2026-11", "2026-12"):
        if store.published(gc, ym) is None:
            store.publish(store.run(gc, ym))
    inp, carried = store.month_input(gc, "2027-01")
    assert carried == "2026-12"                                     # the fall carries into the spring
    dec = store.published(gc, "2026-12")
    assert inp.prior_balance == pytest.approx(dec["balances"], abs=1e-4)


def test_deleting_a_published_month(store):
    gc = store.team(DEMO)
    for ym in ("2026-09", "2026-10", "2026-11"):
        if store.published(gc, ym) is None:
            store.publish(store.run(gc, ym))
    with pytest.raises(ValueError):
        store.unpublish(gc, "2026-10")                  # November is published and builds on October
    store.unpublish(gc, "2026-11")
    again = reopen(store)
    assert again.published(gc, "2026-11") is None
    assert again.month_input(gc, "2026-11")[1] == "2026-10"         # it can be run again, from October's balances
    with pytest.raises(ValueError):
        again.unpublish(gc, "2026-11")                  # already gone
    again.publish(again.run(gc, "2026-11"))
    assert again.published(gc, "2026-11") is not None
