"""Lock and re-run: the GRD locks an RA on a night or blocks an RA from a night, and the solver re-optimizes the rest.
Run from the app folder:  python -m pytest -q"""
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scheduler.ledger import check_rules  # noqa: E402
from scheduler.model import LockConflict, MonthInput, UNAVAILABLE, check_locks, solve  # noqa: E402
from test_checks import OCT, small_month  # noqa: E402

D = lambda k: date(2026, 10, k)  # noqa: E731


def test_locks_are_kept_and_rules_still_hold():
    inp = small_month()
    first = solve(inp)["assignments"]
    # Lock someone who was NOT on duty, on a few nights spread out, so the solver has to move others around.
    picks = []
    for k in (6, 13, 20, 27):
        r = next(r for r in inp.ras if r not in first[D(k)])
        picks.append((r, D(k)))
    inp.locked = set(picks)
    res = solve(inp)
    for r, d in picks:
        assert res["assignments"][d] == [r]
    assert res["uncovered"] == {}
    assert check_rules(inp, res["assignments"]) == []


def test_blocks_are_respected_and_rules_still_hold():
    inp = small_month()
    first = solve(inp)["assignments"]
    # Block whoever had each of the first ten nights: none of them may be on that night now.
    blocks = {(first[D(k)][0], D(k)) for k in range(1, 11)}
    inp.blocked = blocks
    res = solve(inp)
    for r, d in blocks:
        assert r not in res["assignments"][d]
    assert res["uncovered"] == {}
    assert check_rules(inp, res["assignments"]) == []


def test_block_everyone_on_a_night_leaves_it_uncovered_and_diagnosed():
    inp = small_month()
    inp.blocked = {(r, D(15)) for r in inp.ras}
    res = solve(inp)
    assert res["uncovered"] == {D(15): 1}
    assert next(i for i in res["diagnosis"] if i["date"] == D(15))["type"] == "shortage"


def test_lock_and_block_together():
    inp = small_month()
    inp.locked = {("C", D(9)), ("D", D(16))}
    inp.blocked = {("C", D(10)), ("C", D(11)), ("A", D(16))}
    res = solve(inp)
    assert res["assignments"][D(9)] == ["C"] and res["assignments"][D(16)] == ["D"]
    assert "C" not in res["assignments"][D(10)] + res["assignments"][D(11)]
    assert check_rules(inp, res["assignments"]) == []


def test_conflicting_locks_are_explained_before_solving():
    inp = small_month()
    inp.availability["B", D(20)] = UNAVAILABLE
    inp.locked = {
        ("A", D(1)), ("A", D(2)),                     # back-to-back, and A already has 2 nights the week of Sep 27
        ("B", D(1)),                                  # B worked Sep 30, and Oct 1 needs only 1 RA (A is locked too)
        ("B", D(20)),                                 # Unavailable
        ("C", D(11)), ("C", D(13)), ("C", D(15)), ("C", D(17)),   # 4 nights in the week of Oct 11
        ("D", D(25)),
        ("Zed", D(5)),                                # not on the roster
    }
    inp.blocked = {("D", D(25))}                      # both locked and blocked
    found = " | ".join(check_locks(inp))
    assert "A is locked on back-to-back nights Oct 01 and Oct 02" in found
    assert "A is locked on 4 nights the week of Sep 27" in found
    assert "B is locked on Oct 01 but worked the night before" in found
    assert "2 RAs locked on Thu Oct 01, which needs only 1" in found
    assert "B is locked on Tue Oct 20 but marked Unavailable" in found
    assert "C is locked on 4 nights the week of Oct 11" in found
    assert "D is both locked and blocked on Sun Oct 25" in found
    assert "Zed is locked on Mon Oct 05 but is not on the roster" in found
    with pytest.raises(LockConflict) as e:
        solve(inp)
    assert len(e.value.problems) == len(check_locks(inp))


def test_locks_that_pass_the_check_always_solve():
    """check_locks() is exact: any lock set it accepts gives a schedule that keeps every lock and breaks no rule."""
    import random
    for seed in range(15):
        rng = random.Random(seed)
        inp = small_month()
        inp.coverage = {d: rng.choice([1, 2]) for d in OCT}
        for r in inp.ras:
            for d in rng.sample(OCT, 6):
                inp.availability[r, d] = UNAVAILABLE
        while True:
            cand = (rng.choice(inp.ras), rng.choice(OCT))
            if check_locks(MonthInput(**{**inp.__dict__, "locked": inp.locked | {cand}})):
                break
            inp.locked = inp.locked | {cand}
        inp.time_limit_s = 5
        res = solve(inp)
        assert all(r in res["assignments"][d] for r, d in inp.locked)
        problems = [p for p in check_rules(inp, res["assignments"]) if "needed" not in p]   # gaps are allowed
        assert problems == [], (seed, problems)
