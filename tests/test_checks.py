"""Verification tests. Run from the app folder:  python -m pytest -q"""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scheduler.explain import check_note  # noqa: E402
from scheduler.ledger import check_rules  # noqa: E402
from scheduler.model import AVAILABLE, UNAVAILABLE, MonthInput, solve  # noqa: E402

OCT = [date(2026, 10, d) for d in range(1, 32)]


def small_month():
    """4 RAs, 1 per night. A worked Sep 27 and Sep 29; B worked Sep 30 (the week of Sep 27 runs to Oct 3)."""
    ras = ["A", "B", "C", "D"]
    avail = {(r, d): AVAILABLE for r in ras for d in OCT}
    prior = {date(2026, 9, 27): ["A"], date(2026, 9, 29): ["A"], date(2026, 9, 30): ["B"]}
    return MonthInput(ras, OCT, avail, {d: 1 for d in OCT}, prior_assignments=prior)


def test_solver_output_passes_independent_rule_check():
    inp = small_month()
    res = solve(inp)
    assert res["uncovered"] == {}
    assert check_rules(inp, res["assignments"]) == []


def test_month_boundary_limits():
    res = solve(small_month())
    assert "B" not in res["assignments"][date(2026, 10, 1)]                  # B worked Sep 30
    assert sum("A" in res["assignments"][date(2026, 10, k)] for k in (1, 2, 3)) <= 1   # A already has 2 that week


def test_rule_check_catches_planted_violations():
    inp = small_month()
    plan = {d: list(rs) for d, rs in solve(inp)["assignments"].items()}
    plan[date(2026, 10, 1)] = ["B"]                                   # back-to-back with Sep 30
    plan[date(2026, 10, 2)] = ["A"]
    plan[date(2026, 10, 3)] = ["A"]                                   # A: 4 nights in the week of Sep 27
    inp.availability["C", date(2026, 10, 5)] = UNAVAILABLE
    plan[date(2026, 10, 5)] = ["C"]                                   # C on an Unavailable date
    plan[date(2026, 10, 6)] = []                                      # uncovered night
    found = " | ".join(check_rules(inp, plan))
    assert "B also on duty 2026-09-30" in found
    assert "A has 4 nights" in found
    assert "C assigned on an Unavailable date" in found
    assert "2026-10-06: 0 on duty, 1 needed" in found


def test_uncovered_nights_are_diagnosed():
    inp = small_month()
    inp.coverage[date(2026, 10, 10)] = 2
    for r in ("B", "C", "D"):
        inp.availability[r, date(2026, 10, 10)] = UNAVAILABLE           # only A available, 2 needed
    res = solve(inp)
    issue = next(i for i in res["diagnosis"] if i["date"] == date(2026, 10, 10))
    assert issue["type"] == "shortage" and sum(res["uncovered"].values()) == 1


FACTS = {
    "team": "Test Staff", "month": "November 2026",
    "even_share_per_ra": {"weekend": "2.00", "weekday": "3.33"},
    "even_split_nights": {"weekend": "2", "weekday": "3 or 4"},
    "all_nights_covered": True, "uncovered_nights": [],
    "ras": [
        {"ra": "Diego", "weekday_nights": 3, "weekend_nights": 3, "weekday_balance_start": "+0.33",
         "weekday_balance_end": "+0.00", "weekend_balance_start": "-2.33", "weekend_balance_end": "-1.33",
         "preferred_granted": "3 of 6", "flags": ["weekend above even split: started the month at -2.33"]},
        {"ra": "Brooke", "weekday_nights": 4, "weekend_nights": 1, "weekday_balance_start": "-0.67",
         "weekday_balance_end": "+0.00", "weekend_balance_start": "+0.67", "weekend_balance_end": "-0.33",
         "preferred_granted": "4 of 5", "flags": ["weekend below even split: started the month at +0.67"]},
    ],
}


def test_note_check_accepts_a_faithful_note():
    note = ("- All nights in November 2026 are covered.\n"
            "- Diego has 3 weekend nights, more than an even split, because Diego started the month at -2.33.\n"
            "- Brooke has 1 weekend night because Brooke started the month at +0.67, ahead on weekend duty.")
    assert check_note(note, FACTS) == []


def test_note_check_rejects_planted_errors():
    bad = {
        "wrong count": "- Diego worked 5 weekend nights.",
        "number from another RA": "- Diego started the month at +0.67.",
        "invented name": "- Zoe got 4 of 5 Preferred nights.",
        "invented name mid-sentence": "- Coverage is complete and Marcus has 3 weekend nights.",
        "pronoun": "- Diego has 3 weekend nights because he started behind.",
    }
    for label, note in bad.items():
        assert check_note(note, FACTS), f"checker missed: {label}"
